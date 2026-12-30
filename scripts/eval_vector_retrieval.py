"""Isolated synthetic historical Chinese evaluation harness for Stage 1 vector retrieval.

Compares on a deterministic, zero-personal-data synthetic corpus (~24 docs, 84 queries
across 7 categories):
  1. vector_only  (current production src.vector_search document ranking)
  2. bm25_only    (current production src.search FTS5 BM25)
  3. hybrid_rrf   (doc-level Reciprocal Rank Fusion, k=60, eval-only prototype)

Also quantifies:
  - cross-page chunk era-filter semantics (production ALL-spans vs candidate ANY-span)
  - chunk-size sensitivity (124/15 fallback trap vs 400/60 vs 800/100)
  - coverage-summary cold vs epoch-cached latency
  - get_chunk_context overlap deduplication and boundary guards
  - optional on-disk scan benchmark (--scale-chunks N --scale-dim D)
  - optional paired passage ranking timings (--compare-acceleration)

NOTE: This script uses deterministic lexical-character/bigram hashed vectors.
It verifies pipeline mechanics, ranking math, filters, cross-page behavior, staleness,
location accuracy, and SQLite latency — it MUST NOT be reported as real semantic cloud
embedding quality. The optional scale benchmark uses seeded random unit vectors.
"""
from __future__ import annotations

import argparse
from contextlib import closing
from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from typing import Any
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import chunk_index, pagetime, repo, search
from src.business_pipeline import bind_index
from src.db import LIB_DB_NAME, connect, init_library
from src.filters import DocFilter
from src.model_access.services import save_service, service_capabilities
from src.textnorm import normalize, prepare_for_index
from src.vector_search import (
    clear_coverage_cache,
    get_chunk_context,
    inspect_vector_status,
    search_documents,
)


# ---------------------------------------------------------------------------
# Deterministic offline lexical-hash embedder (zero network, reproducible)
# ---------------------------------------------------------------------------

class OfflineBowRawProvider:
    """Deterministic unit-norm char + bigram feature hashing embedder."""

    def __init__(self, dim: int = 256):
        self.dim = dim
        self.query_calls = 0
        self.passage_calls = 0

    def _encode_one(self, text: str) -> list[float]:
        norm_text = ''.join(ch for ch in normalize(text).lower() if not ch.isspace())
        vec = np.zeros(self.dim, dtype=np.float64)
        tokens: list[tuple[str, float]] = []
        for ch in norm_text:
            tokens.append((f'c:{ch}', 0.4))
        for i in range(len(norm_text) - 1):
            tokens.append((f'b:{norm_text[i:i+2]}', 1.0))
        for i in range(len(norm_text) - 2):
            tokens.append((f't:{norm_text[i:i+3]}', 0.8))
        if not tokens:
            vec[0] = 1.0
        else:
            for tok, weight in tokens:
                digest = hashlib.blake2b(tok.encode('utf-8'), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], 'little') % self.dim
                sign = 1.0 if (digest[4] & 1) == 0 else -1.0
                vec[idx] += sign * weight
            n = float(np.linalg.norm(vec))
            if n > 1e-12:
                vec /= n
            else:
                vec[0] = 1.0
        return vec.astype(np.float32).tolist()

    def set_control(self, callback) -> None:
        self._control = callback

    def raw(self, texts: list[str], query: bool = False) -> np.ndarray:
        if query:
            self.query_calls += len(texts)
        else:
            self.passage_calls += len(texts)
        return np.stack([np.asarray(self._encode_one(t), dtype=np.float32) for t in texts], axis=0)

    def embed_passages(self, texts: list[str]) -> list[list[float]]:
        self.passage_calls += len(texts)
        return [self._encode_one(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        self.query_calls += 1
        return self._encode_one(text)

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Synthetic historical Chinese benchmark corpus (zero personal data)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class SynthDoc:
    key: str
    title: str
    author: str
    doc_type: str
    pub_year: str | None
    tags: tuple[str, ...]
    identifier: str
    pages: tuple[str, ...]
    page_times: dict[int, tuple[int, int, str]]  # 1-based page -> (y1, y2, confidence)


CORPUS: tuple[SynthDoc, ...] = (
    SynthDoc(
        key='huning_loan',
        title='沪宁铁路借款合同汇编',
        author='交通部路政司',
        doc_type='档案',
        pub_year='1934',
        tags=('铁路', '金融'),
        identifier='沪铁-1934-001',
        pages=(
            '民国二十三年三月，交通部路政司为沪宁铁路续借英款事，致电上海市银行公会商议抵押担保及利息摊还细则。全案档号沪铁-1934-001，拟由江海关关税盈余拨充担保准备。',
            '第二条款载明：债券面额英镑二百五十万，年息五厘，分三十年偿清。苏州、无锡两站货运进款按月解交中国银行保管，不得挪充他用。',
        ),
        page_times={1: (1934, 1934, 'confirmed'), 2: (1934, 1934, 'confirmed')},
    ),
    SynthDoc(
        key='suzhou_qianzhuang',
        title='苏州钱庄同业公会年报',
        author='苏州钱庄公会',
        doc_type='年报',
        pub_year='1936',
        tags=('金融', '苏州'),
        identifier='苏钱-1936-004',
        pages=(
            '民国二十四年苏州各钱庄汇划总银数较上年缩减一成二，主因银价波动及农产出口呆滞。同业议定暂缓扩充放款，优先支持丝厂周转资金。',
            '附录统计载明民国二十五年春季拆息平均每千两每日二钱三分，票据交换额以观前街聚源庄居首。',
        ),
        page_times={1: (1935, 1935, 'confirmed'), 2: (1936, 1936, 'pending')},
    ),
    SynthDoc(
        key='cross_era_telegram',
        title='江南急电辑存（跨年卷）',
        author='财政部秘档',
        doc_type='档案',
        pub_year='1938',
        tags=('财政', '电报'),
        identifier='财电-1938-019',
        pages=(
            '民国二十年五月急电：长江水灾致沿线米价飞涨，拟请免征转口厘金两个月，并由上海各行筹措急赈借款五十万元。',
            '民国二十七年八月续电：战时航运受阻，苏北盐斤改由公路转运，请增发运输通行证并核减附加税。',
        ),
        page_times={1: (1931, 1931, 'confirmed'), 2: (1938, 1938, 'confirmed')},
    ),
    SynthDoc(
        key='customs_tariff',
        title='江海关税则修订纪要',
        author='江海关监督署',
        doc_type='档案',
        pub_year='1929',
        tags=('关税', '上海'),
        identifier='江关-1929-007',
        pages=(
            '民國十八年國定進口稅則實施後，棉紗與機械器材改按從價徵收，江海關稅收明顯增長。滬上洋行屢次具呈請求緩期執行。',
            '關於轉口稅及子口半稅之撤廢方案，海關總稅務司署與財政部關務署往復函商，擬於次年元旦分區推行。',
        ),
        page_times={1: (1929, 1929, 'confirmed'), 2: (1929, 1929, 'confirmed')},
    ),
    SynthDoc(
        key='nanjing_mint',
        title='南京造币厂整理案卷',
        author='财政部钱币司',
        doc_type='档案',
        pub_year='1933',
        tags=('货币', '金融', '南京'),
        identifier='宁币-1933-012',
        pages=(
            '废两改元颁行以后，上海银炉停铸银锭，全部银元改由中央造币厂统一铸造，每枚含纯银二十三克四九三四四八。',
            '南京方面另行核对各省辅币成色，禁止地方私铸铜元流通，以维法币发行前之币制统一。',
        ),
        page_times={1: (1933, 1933, 'confirmed'), 2: (1933, 1933, 'confirmed')},
    ),
    SynthDoc(
        key='qing_late_rail',
        title='清末沪杭甬铁路收归商办折稿',
        author='盛宣怀',
        doc_type='奏折',
        pub_year='1908',
        tags=('铁路', '清末'),
        identifier='清邮-1908-002',
        pages=(
            '光绪三十四年，邮传部奏请厘定沪杭甬铁路借款权限，浙苏两省绅商力争自办，创办苏路公司与浙路公司以拒外资侵入。',
            '商股认缴踊跃，惟路轨钢材仍须向汉阳铁厂及外国洋行订购，筹款周转尤为吃紧。',
        ),
        page_times={1: (1908, 1908, 'confirmed'), 2: (1908, 1908, 'confirmed')},
    ),
    SynthDoc(
        key='wartime_prices',
        title='战时江南米价与配给调查',
        author='上海市社会局',
        doc_type='调查报告',
        pub_year='1942',
        tags=('物价', '战时', '上海'),
        identifier='沪社-1942-031',
        pages=(
            '民国三十一年秋，米市平粜局每日按户口凭证配售糙米，每石市价涨逾三千元，市民排队长达数里。',
            '报告建议限制囤积居奇，并由米粮公会定期申报存米数量，违者移送主管机关议处。',
        ),
        page_times={1: (1942, 1942, 'confirmed'), 2: (1942, 1942, 'confirmed')},
    ),
    SynthDoc(
        key='canal_shipping',
        title='大运河江南段驳船航运记事',
        author='苏北航运公所',
        doc_type='日记',
        pub_year='1935',
        tags=('航运', '水利'),
        identifier='苏航-1935-008',
        pages=(
            '冬令枯水期，镇江至常州段河道淤浅，驳船载重减半，粮商多改由沪宁铁路转运。',
            '春汛后闸口开启，轮船拖带木船畅行无阻，运费较铁路低廉三成。',
        ),
        page_times={1: (1935, 1935, 'confirmed'), 2: (1935, 1935, 'confirmed')},
    ),
    SynthDoc(
        key='bank_reserve',
        title='上海市银行公会准备金检查录',
        author='上海市银行公会',
        doc_type='档案',
        pub_year='1935',
        tags=('金融', '上海'),
        identifier='沪银-1935-015',
        pages=(
            '民国二十四年十一月法币政策实施，各发钞银行须将库存白银移交发行准备管理委员会保管。',
            '联合准备委员会按旬公告兑换准备金额，以现金准备六成、保证准备四成为原则。',
        ),
        page_times={1: (1935, 1935, 'confirmed'), 2: (1935, 1935, 'confirmed')},
    ),
    SynthDoc(
        key='silk_export',
        title='无锡丝业出口衰退调查',
        author='无锡工商联合会',
        doc_type='调查报告',
        pub_year='1932',
        tags=('丝业', '外贸'),
        identifier='锡丝-1932-005',
        pages=(
            '欧美经济恐慌波及江南生丝出口，无锡各缫丝厂停工半数，茧行垫款无法收回，牵动当地钱庄信贷。',
            '公会呈请铁道部酌减生丝货运费率，并由省立农民银行发放低息抵押贷款。',
        ),
        page_times={1: (1932, 1932, 'confirmed'), 2: (1932, 1932, 'confirmed')},
    ),
    SynthDoc(
        key='long_railway_chronicle',
        title='近代江南铁路建设计划长编',
        author='铁道研究社',
        doc_type='专著',
        pub_year='1947',
        tags=('铁路', '长编'),
        identifier='铁编-1947-001',
        pages=(
            ('第一章 路网规划与勘测\n\n' + '本编论述民国以来沪宁、沪杭甬及京赣各线勘测经过。测量队员沿太湖东岸逐段记录地形标高与桥梁跨度。' * 12
             + '\n\n第二章 债券发行与外资谈判\n\n' + '民国二十五年铁道部复拟发行建设公债一千万元，委托中央、中国、交通三行承销，并以路产盈余及车站租金备付本息。' * 6),
            ('第三章 车站仓储与货运调度\n\n' + '上海北站与南京下关站均增设货栈及转轨线，煤铁、棉花、米麦分棚堆存，装卸效率较前倍增。' * 10
             + '\n\n第四章 战后复线修复工程\n\n' + '民国三十六年春，工务处采购枕木八十万根，集中修复被毁钢梁，客货列车逐步恢复全线通车。' * 10),
        ),
        page_times={1: (1936, 1936, 'confirmed'), 2: (1947, 1947, 'confirmed')},
    ),
    SynthDoc(
        key='postal_savings',
        title='邮政储金汇业局章程汇编',
        author='交通部邮政总局',
        doc_type='法规',
        pub_year='1931',
        tags=('金融', '邮政'),
        identifier='邮储-1931-003',
        pages=(
            '邮政储金分存簿储金、定期储金与小额储金三种，各地邮局代办收付，息率按季度公告。',
            '汇业局资金不得投入高风险投机市场，须以购买国债、铁路债券及拆放国家银行为限。',
        ),
        page_times={1: (1931, 1931, 'confirmed'), 2: (1931, 1931, 'confirmed')},
    ),
    SynthDoc(
        key='salt_tax',
        title='两淮盐务稽核所年度报告',
        author='盐务稽核总所',
        doc_type='年报',
        pub_year='1930',
        tags=('盐务', '财政'),
        identifier='淮盐-1930-009',
        pages=(
            '民国十九年两淮场产盐斤总量达九百余万担，稽核所严格执行称重放盐与税票核销制度，杜绝私盐漏税。',
            '盐税收入除充作外债偿付基金外，余款悉数拨解国库统筹支配。',
        ),
        page_times={1: (1930, 1930, 'confirmed'), 2: (1930, 1930, 'confirmed')},
    ),
    SynthDoc(
        key='cotton_mill',
        title='上海华商纱厂联合会会议录',
        author='华商纱厂联合会',
        doc_type='档案',
        pub_year='1934',
        tags=('工业', '上海'),
        identifier='沪纱-1934-022',
        pages=(
            '议决向全国经济委员会建议设立棉业统制委员会，改良原棉品质并协调纱厂工时以缓解滞销。',
            '各厂反映电力成本与运输附加税过高，呼吁铁道部与航运局给予大宗原料优惠运价。',
        ),
        page_times={1: (1934, 1934, 'confirmed'), 2: (1934, 1934, 'confirmed')},
    ),
    SynthDoc(
        key='port_warehouse',
        title='南京下关码头栈房租赁规程',
        author='南京市政公所',
        doc_type='法规',
        pub_year='1928',
        tags=('航运', '南京'),
        identifier='宁港-1928-011',
        pages=(
            '凡船只靠泊下关码头卸货，须提前二十四小时申报舱单与货物类别，危险品另库隔离存放。',
            '仓租按日计收，超过三十日无人提领者，由管理处登报催告并依法变价充抵费用。',
        ),
        page_times={1: (1928, 1928, 'confirmed'), 2: (1928, 1928, 'confirmed')},
    ),
    SynthDoc(
        key='chamber_minutes',
        title='上海总商会商事公断处纪要',
        author='上海总商会',
        doc_type='档案',
        pub_year='1927',
        tags=('商会', '上海'),
        identifier='沪商-1927-006',
        pages=(
            '民国十六年审理钱业汇票拒付纠纷多起，均以商业习惯与往来账册为佐证，尽量达成庭外和解。',
            '公断书经双方画押后移请地方审判厅备查，成为商界维持信用秩序之重要机制。',
        ),
        page_times={1: (1927, 1927, 'confirmed'), 2: (1927, 1927, 'confirmed')},
    ),
    SynthDoc(
        key='land_survey',
        title='江苏省田赋土地陈报清册',
        author='江苏民政厅',
        doc_type='年报',
        pub_year='1935',
        tags=('财政', '农业'),
        identifier='苏赋-1935-018',
        pages=(
            '各县清丈土地完成后重新厘定科则，革除旧有飞洒诡寄积弊，农村小农税负有所减轻。',
            '县府设立田赋征收处，收据实行三联制，严禁书吏浮收勒索。',
        ),
        page_times={1: (1935, 1935, 'confirmed'), 2: (1935, 1935, 'confirmed')},
    ),
    SynthDoc(
        key='foreign_bank',
        title='汇丰麦加利等行对华借款备忘',
        author='外交部档案处',
        doc_type='档案',
        pub_year='1924',
        tags=('外债', '金融'),
        identifier='外债-1924-004',
        pages=(
            '民国十三年复核既有铁路及善后借款本息表，确认关税及盐余担保优先次序。',
            '关于借款续展利率调整，双方仍待北京财务委员会提出具体折衷办法。',
        ),
        page_times={1: (1924, 1924, 'confirmed'), 2: (1924, 1924, 'confirmed')},
    ),
    SynthDoc(
        key='stale_edit_doc',
        title='旧版电报改字测试卷',
        author='档案校勘室',
        doc_type='档案',
        pub_year='1936',
        tags=('校准',),
        identifier='校字-1936-099',
        pages=(
            '原始记录载有秘密校准词青铜器铭文考释甲乙丙丁，后续校对将替换此段正文以验证旧向量定位失效提示。',
        ),
        page_times={1: (1936, 1936, 'confirmed')},
    ),
    SynthDoc(
        key='distractor_aviation',
        title='现代民用航空气象观测规范',
        author='气象研究所',
        doc_type='规范',
        pub_year='1988',
        tags=('气象', '航空'),
        identifier='气象-1988-001',
        pages=(
            '本章规定机场跑道视程自动传感器安装高度、校准周期及雷暴雷达回波分级标准。',
            '卫星云图每三十分钟接收一次，供航路气象台制作高空风温预报。',
        ),
        page_times={1: (1988, 1988, 'confirmed'), 2: (1988, 1988, 'confirmed')},
    ),
    SynthDoc(
        key='distractor_botany',
        title='秦岭高山植被样方调查录',
        author='植物调查队',
        doc_type='调查报告',
        pub_year='1992',
        tags=('植物', '生态'),
        identifier='植物-1992-003',
        pages=(
            '海拔二千四百米以上以巴山冷杉与太白红杉为主，林下苔藓层覆盖度达百分之八十五。',
            '样方记录显示箭竹群落在背阴坡更新良好，偶见野生羚牛取食痕迹。',
        ),
        page_times={1: (1992, 1992, 'confirmed'), 2: (1992, 1992, 'confirmed')},
    ),
    SynthDoc(
        key='distractor_software',
        title='分布式文件系统协议草案',
        author='计算技术室',
        doc_type='报告',
        pub_year='2015',
        tags=('计算机',),
        identifier='计算-2015-007',
        pages=(
            '客户端通过一致性哈希环定位分片主节点，心跳超时后触发租约续期与日志重放机制。',
            '副本同步支持异步快照与校验和比对，用于减少冷数据巡检开销。',
        ),
        page_times={1: (2015, 2015, 'confirmed'), 2: (2015, 2015, 'confirmed')},
    ),
    SynthDoc(
        key='undated_memo',
        title='佚年江南杂钞',
        author='佚名',
        doc_type='抄本',
        pub_year=None,
        tags=('杂钞',),
        identifier='杂钞-无年-001',
        pages=(
            '钞本记述某年苏松常各府米船过卡纳捐旧例，惜封面残缺，未注具体出版年代。',
        ),
        page_times={},
    ),
    SynthDoc(
        key='traditional_scroll',
        title='清代漕運與蘇州倉廩雜錄',
        author='蘇州知府署',
        doc_type='档案',
        pub_year='1895',
        tags=('漕运', '清末'),
        identifier='清漕-1895-003',
        pages=(
            '光緒二十一年，蘇州糧道核查常平倉積穀與漕運剝船數目，飭令各縣按期盤點，嚴禁虧短黴變。',
        ),
        page_times={1: (1895, 1895, 'confirmed')},
    ),
)


@dataclass(frozen=True)
class EvalQuery:
    qid: str
    category: str
    text: str
    expected_keys: tuple[str, ...]  # empty tuple = negative / zero-answer expectation
    filters: dict[str, Any] | None = None
    expected_pages: dict[str, tuple[int, ...]] | None = None


def build_queries() -> list[EvalQuery]:
    queries: list[EvalQuery] = []

    def add(cat: str, text: str, expected: tuple[str, ...], *, filters: dict[str, Any] | None = None,
            pages: dict[str, tuple[int, ...]] | None = None) -> None:
        queries.append(EvalQuery(f'{cat}_{len(queries)+1:02d}', cat, text, expected, filters, pages))

    # 1. Exact named entities & archive codes (12)
    add('exact_entity', '沪宁铁路借款合同 沪铁-1934-001', ('huning_loan',))
    add('exact_entity', '英镑二百五十万 交通部路政司', ('huning_loan',))
    add('exact_entity', '观前街聚源庄 苏州钱庄', ('suzhou_qianzhuang',))
    add('exact_entity', '中央造币厂 纯银二十三克', ('nanjing_mint',))
    add('exact_entity', '盛宣怀 邮传部 苏路公司', ('qing_late_rail',))
    add('exact_entity', '米市平粜局 上海市社会局', ('wartime_prices',))
    add('exact_entity', '发行准备管理委员会 联合准备委员会', ('bank_reserve',))
    add('exact_entity', '无锡缫丝厂 省立农民银行', ('silk_export',))
    add('exact_entity', '邮政储金汇业局 存簿储金', ('postal_savings',))
    add('exact_entity', '两淮盐务稽核所 私盐漏税', ('salt_tax',))
    add('exact_entity', '棉业统制委员会 华商纱厂联合会', ('cotton_mill',))
    add('exact_entity', '商事公断处 地方审判厅', ('chamber_minutes',))

    # 2. Archaic / Traditional / Simplified variants (12)
    add('archaic_variant', '国定进口税则 江海关 税收增长', ('customs_tariff',))
    add('archaic_variant', '轉口稅 子口半稅 海關總稅務司署', ('customs_tariff',))
    add('archaic_variant', '光绪二十一年 苏州粮道 常平仓 漕运', ('traditional_scroll',))
    add('archaic_variant', '剝船 盤點 黴變 蘇州', ('traditional_scroll',))
    add('archaic_variant', '滬杭甬鐵路 漢陽鐵廠 鋼材', ('qing_late_rail',))
    add('archaic_variant', '滬寧鐵路 蘇州 無錫 貨運', ('huning_loan',))
    add('archaic_variant', '廢兩改元 銀爐 銀元', ('nanjing_mint',))
    add('archaic_variant', '法幣 庫存白銀 保證準備', ('bank_reserve',))
    add('archaic_variant', '田賦 飛灑詭寄 書吏 浮收', ('land_survey',))
    add('archaic_variant', '善後借款 關稅 鹽餘 擔保', ('foreign_bank',))
    add('archaic_variant', '米糧公會 囤積居奇 糙米', ('wartime_prices',))
    add('archaic_variant', '厘金 急赈借款 航运受阻', ('cross_era_telegram',))

    # 3. Conceptual modern-phrasing queries (16)
    add('conceptual', '铁路修筑向外国借款的担保和利息偿还办法', ('huning_loan', 'qing_late_rail', 'foreign_bank'))
    add('conceptual', '钱庄在经济波动时期如何收紧信贷放款', ('suzhou_qianzhuang', 'silk_export'))
    add('conceptual', '海关调整进口税率对外国商行的影响', ('customs_tariff',))
    add('conceptual', '统一货币取消银两铸造银元的改革', ('nanjing_mint',))
    add('conceptual', '抗战时期大城市粮食短缺和按户配给制度', ('wartime_prices',))
    add('conceptual', '内河水运枯水期与铁路运输成本比较', ('canal_shipping',))
    add('conceptual', '银行发行纸币的白银储备和监管规定', ('bank_reserve',))
    add('conceptual', '世界经济危机对江南出口丝绸工厂的打击', ('silk_export',))
    add('conceptual', '邮政系统吸纳民间存款后的资金投向限制', ('postal_savings',))
    add('conceptual', '盐税稽查管理与偿还外债的财政分配', ('salt_tax',))
    add('conceptual', '棉纺织行业遭遇滞销请求政府降运费', ('cotton_mill',))
    add('conceptual', '码头货物申报仓储收费与逾期处理规定', ('port_warehouse',))
    add('conceptual', '商会仲裁解决票据纠纷和维护商业信用', ('chamber_minutes',))
    add('conceptual', '土地清丈消除税赋弊端与改革征收程序', ('land_survey',))
    add('conceptual', '战后修复被破坏的铁路桥梁和轨道工程', ('long_railway_chronicle',))
    add('conceptual', '清末地方绅商抵制外国资本夺取路权', ('qing_late_rail',))

    # 4. Cross-page evidence queries (12)
    add('cross_page', '续借英款 债券面额英镑二百五十万 货运进款', ('huning_loan',), pages={'huning_loan': (1, 2)})
    add('cross_page', '银价波动 拆息平均每千两每日二钱三分', ('suzhou_qianzhuang',), pages={'suzhou_qianzhuang': (1, 2)})
    add('cross_page', '急赈借款五十万元 苏北盐斤公路转运', ('cross_era_telegram',), pages={'cross_era_telegram': (1, 2)})
    add('cross_page', '国定进口税则 子口半税撤废', ('customs_tariff',), pages={'customs_tariff': (1, 2)})
    add('cross_page', '中央造币厂 私铸铜元', ('nanjing_mint',), pages={'nanjing_mint': (1, 2)})
    add('cross_page', '苏路公司 汉阳铁厂订购钢材', ('qing_late_rail',), pages={'qing_late_rail': (1, 2)})
    add('cross_page', '配售糙米 限制囤积居奇', ('wartime_prices',), pages={'wartime_prices': (1, 2)})
    add('cross_page', '镇江常州淤浅 运费较铁路低廉三成', ('canal_shipping',), pages={'canal_shipping': (1, 2)})
    add('cross_page', '库存白银移交 现金准备六成保证准备四成', ('bank_reserve',), pages={'bank_reserve': (1, 2)})
    add('cross_page', '茧行垫款 酌减生丝货运费率', ('silk_export',), pages={'silk_export': (1, 2)})
    add('cross_page', '太湖东岸勘测 采购枕木八十万根', ('long_railway_chronicle',), pages={'long_railway_chronicle': (1, 2)})
    add('cross_page', '定额存簿储金 铁路债券拆放国家银行', ('postal_savings',), pages={'postal_savings': (1, 2)})

    # 5. Short archival docs with page-time filtering (12)
    add('cross_page_era', '急赈借款 米价飞涨', ('cross_era_telegram',), filters={'timeFrom': '1931', 'timeTo': '1931'})
    add('cross_page_era', '盐斤公路转运 增发通行证', ('cross_era_telegram',), filters={'timeFrom': '1938', 'timeTo': '1938'})
    add('cross_page_era', '苏州钱庄 丝厂周转资金', ('suzhou_qianzhuang',), filters={'timeFrom': '1935', 'timeTo': '1935', 'confirmedOnly': True})
    add('cross_page_era', '拆息 票据交换 聚源庄', ('suzhou_qianzhuang',), filters={'timeFrom': '1936', 'timeTo': '1936'})
    add('cross_page_era', '拆息 票据交换 聚源庄', (), filters={'timeFrom': '1936', 'timeTo': '1936', 'confirmedOnly': True})
    add('cross_page_era', '沪宁铁路 借款担保', ('huning_loan',), filters={'timeFrom': '1934', 'timeTo': '1934', 'confirmedOnly': True})
    add('cross_page_era', '法币政策 准备金', ('bank_reserve',), filters={'timeFrom': '1935', 'timeTo': '1935'})
    add('cross_page_era', '建设公债 承销', ('long_railway_chronicle',), filters={'timeFrom': '1936', 'timeTo': '1936'})
    add('cross_page_era', '枕木 钢梁 全线通车', ('long_railway_chronicle',), filters={'timeFrom': '1947', 'timeTo': '1947'})
    add('cross_page_era', '米船过卡纳捐 佚年', ('undated_memo',), filters={'unknownYearOnly': True})
    add('cross_page_era', '漕运 积谷', ('traditional_scroll',), filters={'pubFrom': '1890', 'pubTo': '1900'})
    add('cross_page_era', '机场跑道 雷暴雷达', ('distractor_aviation',), filters={'pubFrom': '1980', 'pubTo': '1990'})

    # 6. Long document multi-chunk evidence (10)
    add('long_doc_evidence', '建设公债一千万元 中央中国交通三行', ('long_railway_chronicle',))
    add('long_doc_evidence', '太湖东岸 地形标高 桥梁跨度', ('long_railway_chronicle',))
    add('long_doc_evidence', '上海北站 南京下关站 货栈转轨线', ('long_railway_chronicle',))
    add('long_doc_evidence', '煤铁棉花米麦 分棚堆存 装卸效率', ('long_railway_chronicle',))
    add('long_doc_evidence', '工务处 枕木八十万根 修复钢梁', ('long_railway_chronicle',))
    add('long_doc_evidence', '沪宁 沪杭甬 京赣各线勘测', ('long_railway_chronicle',))
    add('long_doc_evidence', '车站租金 路产盈余 备付本息', ('long_railway_chronicle',))
    add('long_doc_evidence', '战后复线修复工程 恢复全线通车', ('long_railway_chronicle',))
    add('long_doc_evidence', '铁路 金融', ('huning_loan', 'suzhou_qianzhuang', 'bank_reserve', 'long_railway_chronicle'))
    add('long_doc_evidence', '上海 税 财政', ('customs_tariff', 'wartime_prices', 'bank_reserve', 'land_survey'))

    # 7. Negative / zero-answer & staleness queries (10)
    add('negative_and_stale', '量子纠缠超导芯片光刻工艺', ())
    add('negative_and_stale', '火星基地甲烷燃料加注规范', ())
    add('negative_and_stale', '深海热泉生态群落基因组测序', ())
    add('negative_and_stale', '中世纪欧洲封建庄园小麦轮作', ())
    add('negative_and_stale', '区块链智能合约零知识证明', ())
    add('negative_and_stale', '南极冰盖钻孔同位素测年报告', ())
    add('negative_and_stale', '半导体封装测试良率优化算法', ())
    add('negative_and_stale', '沪宁铁路借款合同', (), filters={'pubFrom': '1990', 'pubTo': '2000'})
    add('negative_and_stale', '青铜器铭文考释甲乙丙丁', ())  # edited away before eval -> stale chunk must NOT recall
    add('negative_and_stale', '机场跑道视程自动传感器', ('distractor_aviation',))

    return queries


def _populate_library(root: Path, *, chunk_size: int, overlap: int, raw_provider: OfflineBowRawProvider) -> tuple[dict[str, int], dict[int, str], chunk_index.ChunkEmbedder]:
    init_conn, _ = init_library(root)
    init_conn.close()
    key_to_id: dict[str, int] = {}
    id_to_key: dict[int, str] = {}
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        for doc in CORPUS:
            did = repo.create_document(conn, doc.title)
            meta: dict[str, Any] = {'author': doc.author, 'doc_type': doc.doc_type, 'identifier': doc.identifier}
            if doc.pub_year is not None:
                meta['pub_year'] = doc.pub_year
            repo.apply_meta(conn, did, meta, 'manual')
            key_to_id[doc.key] = did
            id_to_key[did] = doc.key
            fid = repo.add_file(
                conn, did, 'source', f'storage/{doc.key}.txt', '.txt',
                hashlib.sha256(doc.key.encode()).hexdigest(),
            )
            for idx, body in enumerate(doc.pages, 1):
                repo.ensure_page_placeholder(conn, did, idx, fid)
                norm, toks = prepare_for_index(body)
                conn.execute(
                    "UPDATE pages SET ocr_text=?, ocr_text_norm=?, ocr_text_seg=?, ocr_status='done' WHERE document_id=? AND page_no=?",
                    (body, norm, toks, did, idx),
                )
            for tag in doc.tags:
                conn.execute('INSERT OR IGNORE INTO tags(name) VALUES (?)', (tag,))
                tid = int(conn.execute('SELECT id FROM tags WHERE name=?', (tag,)).fetchone()[0])
                conn.execute('INSERT OR IGNORE INTO document_tags(document_id, tag_id) VALUES (?,?)', (did, tid))

    for doc in CORPUS:
        did = key_to_id[doc.key]
        for pno, (y1, y2, conf) in doc.page_times.items():
            pagetime.set_time(root, did, pno, y1, f'{y1}', date_start=f'{y1}', date_end=f'{y2}',
                              source='manual', confidence=conf)

    # Register & bind synthetic chunk index space using requested chunking recipe.
    service = save_service({
        'id': 'eval-offline-bow',
        'name': 'Offline BoW Simulator',
        'type': 'embedding',
        'provider': 'custom',
        'protocol': 'openai-compatible',
        'base_url': 'http://127.0.0.1:9999/v1',
        'model': 'offline-bow-v1',
        'enabled': True,
        'capabilities': {'max_input_tokens': 8192},
    })
    service['capabilities'] = service_capabilities(service)
    business = {
        'dimension': raw_provider.dim,
        'max_input_tokens': 8192,
        'text_chunking': {'mode': 'custom', 'size': chunk_size, 'overlap': overlap},
    }
    embedder = chunk_index.ChunkEmbedder(service, business, raw=raw_provider)
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        bind_index(conn, {
            'config': {
                'parser': {'enabled': False, 'model_id': None},
                'embedding': {'enabled': True, 'model_id': service['id'], **business},
            },
            'services': {'embedding': service},
        })
    chunk_index.embed_missing(root, embedder)

    # Simulate an edit on stale_edit_doc AFTER indexing to test stale-chunk exclusion.
    stale_id = key_to_id['stale_edit_doc']
    with closing(connect(root / LIB_DB_NAME)) as conn, conn:
        updated_text = '经校对后替换为全新无关记录：江南桥梁维修工料清单。'
        norm, toks = prepare_for_index(updated_text)
        conn.execute(
            "UPDATE pages SET ocr_text=?, ocr_text_norm=?, ocr_text_seg=? WHERE document_id=? AND page_no=1",
            (updated_text, norm, toks, stale_id),
        )
    return key_to_id, id_to_key, embedder


def _doc_filter_from_dict(f: dict[str, Any] | None) -> tuple[DocFilter | None, tuple[int, int] | None, bool, str | None, str | None]:
    if not f:
        return None, None, False, None, None
    pub_from = int(f['pubFrom']) if f.get('pubFrom') else None
    pub_to = int(f['pubTo']) if f.get('pubTo') else None
    df = DocFilter(pub_year_from=pub_from, pub_year_to=pub_to) if (pub_from or pub_to) else None
    year = (int(f['timeFrom'] or 1), int(f['timeTo'] or 9999)) if (f.get('timeFrom') or f.get('timeTo')) else None
    return df, year, bool(f.get('confirmedOnly', False)), f.get('tag') or None, f.get('docType') or None


def _rrf(rank_lists: list[list[int]], k: int = 60) -> list[int]:
    scores: dict[int, float] = {}
    for ranks in rank_lists:
        for r, did in enumerate(ranks, 1):
            scores[did] = scores.get(did, 0.0) + 1.0 / (k + r)
    return [did for did, _ in sorted(scores.items(), key=lambda item: (-item[1], item[0]))]


def _metrics(ranked_keys: list[str], expected: tuple[str, ...], *, k_recall: int = 10) -> dict[str, float]:
    if not expected:
        return {'is_negative': 1.0, 'top1_fp': 1.0 if ranked_keys else 0.0}
    exp = set(expected)
    top_k = ranked_keys[:k_recall]
    hit_count = sum(1 for key in top_k if key in exp)
    recall = hit_count / len(exp)
    mrr = 0.0
    for idx, key in enumerate(top_k, 1):
        if key in exp:
            mrr = 1.0 / idx
            break
    dcg = sum(1.0 / math.log2(idx + 1) for idx, key in enumerate(top_k, 1) if key in exp)
    idcg = sum(1.0 / math.log2(idx + 1) for idx in range(1, min(len(exp), k_recall) + 1))
    ndcg = dcg / idcg if idcg > 0 else 0.0
    return {'recall': recall, 'mrr': mrr, 'ndcg': ndcg}


def _aggregate(rows: list[dict[str, float]]) -> dict[str, Any]:
    pos = [r for r in rows if not r.get('is_negative')]
    neg = [r for r in rows if r.get('is_negative')]
    return {
        'positiveQueries': len(pos),
        'negativeQueries': len(neg),
        'recall@10': round(sum(r['recall'] for r in pos) / len(pos), 4) if pos else None,
        'mrr@10': round(sum(r['mrr'] for r in pos) / len(pos), 4) if pos else None,
        'ndcg@10': round(sum(r['ndcg'] for r in pos) / len(pos), 4) if pos else None,
        'negativeTop1Returned': sum(int(r['top1_fp']) for r in neg),
    }


def _any_span_hits(lib: Path, query: str, embedder: chunk_index.ChunkEmbedder, filters: dict[str, Any], id_to_key: dict[int, str]) -> list[str]:
    """Eval-only probe: count docs that have a valid chunk where ANY span matches page_times."""
    lo = int(filters.get('timeFrom') or 1)
    hi = int(filters.get('timeTo') or 9999)
    conf = "pt.confidence='confirmed'" if filters.get('confirmedOnly') else "pt.confidence IN ('pending','confirmed')"
    qvec = np.asarray(embedder.embed_query(query), dtype=np.float32)
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        rows = conn.execute(
            f"""SELECT DISTINCT c.id, cs.document_id, v.dim, v.vec
                FROM chunk_vectors v
                JOIN text_chunks c ON c.id = v.chunk_id
                JOIN text_chunk_sets cs ON cs.id = c.set_id
                WHERE v.space_id = ? AND c.state = 'active'
                  AND EXISTS(
                      SELECT 1 FROM chunk_spans s JOIN pages p ON p.id = s.page_id
                      JOIN page_times pt ON pt.document_id = p.document_id AND pt.scan_page_no = p.page_no
                      WHERE s.chunk_id = c.id AND pt.year_int <= ? AND COALESCE(pt.year_end_int, pt.year_int) >= ? AND {conf}
                  )""",
            (embedder.name, hi, lo),
        ).fetchall()
    best: dict[int, float] = {}
    for row in rows:
        sc = float(np.frombuffer(row['vec'], dtype='<f4') @ qvec)
        did = int(row['document_id'])
        if did not in best or sc > best[did]:
            best[did] = sc
    return [id_to_key[did] for did, _ in sorted(best.items(), key=lambda x: (-x[1], x[0]))]


def run_eval(*, chunk_size: int, overlap: int, dim: int) -> dict[str, Any]:
    # save_service must stay in the temporary fixture, even on a developer
    # machine that already has an embedding service with the same ID.
    with tempfile.TemporaryDirectory(prefix='shiliao-vec-eval-') as tmp, patch.dict(
            os.environ, SK_RUNTIME_DIR=str(Path(tmp) / 'runtime')):
        lib = Path(tmp) / 'lib'
        raw = OfflineBowRawProvider(dim=dim)
        key_to_id, id_to_key, embedder = _populate_library(lib, chunk_size=chunk_size, overlap=overlap, raw_provider=raw)

        # Measure status cold vs epoch-cached warm latency.
        clear_coverage_cache()
        t0 = time.perf_counter()
        st_cold = inspect_vector_status(lib, db_epoch='eval-epoch-1')
        status_cold_ms = (time.perf_counter() - t0) * 1000.0
        t1 = time.perf_counter()
        st_warm = inspect_vector_status(lib, db_epoch='eval-epoch-1')
        status_warm_ms = (time.perf_counter() - t1) * 1000.0
        assert st_cold['coverage']['coveredPages'] == st_warm['coverage']['coveredPages']

        # Check cross-page era coverage report for cross_era_telegram (page 1=1931, page 2=1938).
        era_status_1931 = inspect_vector_status(
            lib, filters={'timeFrom': '1931', 'timeTo': '1931'}, scope=[key_to_id['cross_era_telegram']],
        )

        # Check get_chunk_context overlap deduplication on long_railway_chronicle.
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            sample_chunk = conn.execute(
                """SELECT c.id FROM text_chunks c JOIN text_chunk_sets cs ON cs.id = c.set_id
                   WHERE cs.document_id = ? AND c.state = 'active' ORDER BY c.ordinal LIMIT 1""",
                (key_to_id['long_railway_chronicle'],),
            ).fetchone()
            ctx_info = get_chunk_context(conn, key_to_id['long_railway_chronicle'], sample_chunk[0], window=2) if sample_chunk else None

        queries = build_queries()
        per_strategy: dict[str, list[dict[str, float]]] = {'vector_only': [], 'bm25_only': [], 'hybrid_rrf': []}
        per_cat: dict[str, dict[str, list[dict[str, float]]]] = {}
        era_compare = {'all_spans_hits': 0, 'any_span_hits': 0, 'cases': []}
        stale_leaks = 0
        scan_ms_samples: list[float] = []

        for q in queries:
            vec_res = search_documents(lib, q.text, filters=q.filters, limit=20, embedder=embedder)
            scan_ms_samples.append(float(vec_res['scanMs']))
            vec_ids = [r['docId'] for r in vec_res['rows']]
            vec_keys = [id_to_key[did] for did in vec_ids]
            if 'stale_edit_doc' in vec_keys and q.text == '青铜器铭文考释甲乙丙丁':
                stale_leaks += 1

            # BM25 baseline (honoring equivalent filters where CLI supports them).
            df, year, conf_only, tag, dtype = _doc_filter_from_dict(q.filters)
            if q.filters and q.filters.get('unknownYearOnly'):
                with closing(connect(lib / LIB_DB_NAME)) as conn:
                    unk_ids = [int(r[0]) for r in conn.execute("SELECT id FROM documents WHERE pub_year IS NULL OR trim(pub_year)=''")]
                bm25_rows, _ = search.search_grouped(lib, q.text, doc_ids=unk_ids, doc_type=dtype, tag=tag,
                                                     year=year, confirmed_only=conf_only, fields=df, limit=20)
            else:
                bm25_rows, _ = search.search_grouped(lib, q.text, doc_type=dtype, tag=tag,
                                                     year=year, confirmed_only=conf_only, fields=df, limit=20)
            bm25_ids = [int(r['doc_id']) for r in bm25_rows]
            bm25_keys = [id_to_key[did] for did in bm25_ids]

            rrf_ids = _rrf([vec_ids, bm25_ids], k=60)
            rrf_keys = [id_to_key[did] for did in rrf_ids]

            per_cat.setdefault(q.category, {'vector_only': [], 'bm25_only': [], 'hybrid_rrf': []})
            for name, keys in (('vector_only', vec_keys), ('bm25_only', bm25_keys), ('hybrid_rrf', rrf_keys)):
                m = _metrics(keys, q.expected_keys)
                per_strategy[name].append(m)
                per_cat[q.category][name].append(m)

            if q.category == 'cross_page_era' and q.filters and (q.filters.get('timeFrom') or q.filters.get('timeTo')):
                any_keys = _any_span_hits(lib, q.text, embedder, q.filters, id_to_key)
                if q.expected_keys:
                    exp = set(q.expected_keys)
                    all_hit = any(k in exp for k in vec_keys[:5])
                    any_hit = any(k in exp for k in any_keys[:5])
                    era_compare['all_spans_hits'] += int(all_hit)
                    era_compare['any_span_hits'] += int(any_hit)
                    if all_hit != any_hit:
                        era_compare['cases'].append({
                            'qid': q.qid, 'query': q.text, 'filters': q.filters,
                            'expected': list(q.expected_keys), 'allHit': all_hit, 'anyHit': any_hit,
                        })

        with closing(connect(lib / LIB_DB_NAME)) as conn:
            chunk_count = int(conn.execute("SELECT COUNT(*) FROM text_chunks WHERE state='active'").fetchone()[0])

        return {
            'mode': 'offline-bow',
            'warning': 'Deterministic char/bigram hash vectors verify pipeline/filter/location/latency only, NOT real cloud semantic embedding quality.',
            'corpus': {'documents': len(CORPUS), 'activeChunks': chunk_count, 'chunkSize': chunk_size, 'overlap': overlap, 'dim': dim},
            'queries': len(queries),
            'overall': {k: _aggregate(v) for k, v in per_strategy.items()},
            'byCategory': {cat: {s: _aggregate(vals) for s, vals in st.items()} for cat, st in per_cat.items()},
            'crossPageEraCheck': {
                'status1931State': era_status_1931['state'],
                'status1931Reason': era_status_1931['reason'],
                'status1931Coverage': era_status_1931['coverage'],
                'allVsAnyTop5': era_compare,
            },
            'staleChunkLeaks': stale_leaks,
            'contextExpansionCheck': {
                'chunkCount': len(ctx_info['chunkIds']) if ctx_info else 0,
                'segmentCount': len(ctx_info['segments']) if ctx_info else 0,
                'stoppedBefore': ctx_info['stoppedBefore'] if ctx_info else None,
                'stoppedAfter': ctx_info['stoppedAfter'] if ctx_info else None,
            },
            'latencyMs': {
                'statusCold': round(status_cold_ms, 2),
                'statusWarmCached': round(status_warm_ms, 2),
                'scanMedian': round(float(np.median(scan_ms_samples)), 2),
                'scanP95': round(float(np.percentile(scan_ms_samples, 95)), 2),
            },
        }


def _compare_acceleration(lib, prepared, rng, count, repeats):
    from src import vector_acceleration as acceleration
    from src.vector_retrieval import SearchOptions
    from src.vector_search import scan_ranked_documents

    def maintain(action):
        start = time.perf_counter()
        state = acceleration.maintain_index(lib, action, space_id=prepared.space_id)
        if not state['verified'] or state['units'] != count:
            raise AssertionError('快速索引未建立或复核失败。')
        return state, round((time.perf_counter() - start) * 1000, 2)

    built, build_ms = maintain('build')
    _, verify_ms = maintain('verify')
    acceleration.clear_verification_cache()
    samples = {'exact': [], 'fast': []}
    max_error = 0.0
    with closing(connect(lib / LIB_DB_NAME)) as conn:
        conn.execute('BEGIN')
        for iteration in range(repeats + 1):
            query = rng.standard_normal(prepared.dimension).astype(np.float32)
            query /= np.linalg.norm(query)
            ranked = {}
            # Alternate order to avoid always giving one method warmer pages.
            for mode in (('exact', 'fast') if iteration % 2 else ('fast', 'exact')):
                start = time.perf_counter()
                result = scan_ranked_documents(conn, prepared, query, rank_by='passage', max_docs=20,
                                               options=SearchOptions(mode=mode))
                samples[mode].append(1000 * (time.perf_counter() - start))
                rows = result['rankedDocs']
                if (result['searchMode'] != mode or result['indexBackend'] != 'numpy_mmap'
                        or result['scannedUnits'] != count or len(rows) != min(20, count)):
                    raise AssertionError(f'路线回退、扫描不完整或前 20 缺项：{mode}。')
                ranked[mode] = rows
            for left, right in zip(ranked['exact'], ranked['fast'], strict=True):
                if (left['hitId'] != right['hitId'] or left['bestPassage']['spans'] != right['bestPassage']['spans']
                        or abs(left['score'] - right['score']) > 1e-6):
                    raise AssertionError('两种路线的片段顺序、来源或分数不一致。')
                max_error = max(max_error, abs(left['score'] - right['score']))
    times = {}
    for mode, values in samples.items():
        warm = values[1:]
        times[mode] = dict(firstMs=round(values[0], 2), warmMedianMs=round(float(np.median(warm)), 2),
                           warmP95Ms=round(float(np.percentile(warm, 95)), 2), warmMaxMs=round(max(warm), 2))
    return dict(backend=built['backend'], indexBytes=built['indexBytes'], buildMs=build_ms, verifyMs=verify_ms,
                warmPairs=repeats, comparedPairs=repeats + 1, topK=min(20, count), maxScoreError=max_error,
                scope='Local ranking and source hydration only. First fast call verifies file; OS cache not reset.',
                **times)


def run_scale_bench(chunk_count: int, dim: int, *, compare_acceleration=False, repeats=5) -> dict[str, Any]:
    """Time local document and passage scans separately on the same synthetic vectors."""
    if chunk_count < 1 or dim < 1 or repeats < 1:
        raise ValueError('合成块数、向量维度和重复次数必须为正整数。')
    rng = np.random.default_rng(42)
    with tempfile.TemporaryDirectory(prefix='shiliao-vec-scale-') as tmp:
        lib = Path(tmp) / 'scale-lib'
        init_conn, _ = init_library(lib)
        init_conn.close()
        space = f'space-v3:openai-compatible:bench:{dim}:000000000000000000000000'
        vec_dim = dim
        with closing(connect(lib / LIB_DB_NAME)) as conn, conn:
            docs = min(200, chunk_count)
            base_count, extra = divmod(chunk_count, docs)
            actual_chunks = 0
            for d in range(1, docs + 1):
                chunks_per_doc = base_count + int(d <= extra)
                did = repo.create_document(conn, f'合成卷{d}')
                repo.apply_meta(conn, did, {'pub_year': '1935'}, 'manual')
                fid = repo.add_file(conn, did, 'source', f'storage/d{d}.txt', '.txt', f'{d:064x}')
                # Distinct source ranges prevent artificial folding of every
                # passage in a document onto one repeated placeholder span.
                texts = [f'合成卷{d}第{o}条'.ljust(120, '文') for o in range(chunks_per_doc)]
                body = ''.join(texts)
                repo.ensure_page_placeholder(conn, did, 1, fid)
                conn.execute("UPDATE pages SET ocr_text=?, ocr_text_norm=?, ocr_status='done' WHERE document_id=? AND page_no=1",
                             (body, normalize(body), did))
                pid, version_id = conn.execute('SELECT id, version_id FROM pages WHERE document_id=? AND page_no=1', (did,)).fetchone()
                digest = hashlib.sha256(body.encode('utf-8')).hexdigest()
                sid = f'set-{d}'
                conn.execute("INSERT INTO text_chunk_sets(id, document_id, source_file_id, space_id, version_id, scope_json, recipe_json, source_manifest_json, state) VALUES (?,?,?,?,?,'{}','{}','{}','active')",
                             (sid, did, fid, space, version_id))
                mats = rng.standard_normal((chunks_per_doc, vec_dim)).astype(np.float32)
                mats /= np.linalg.norm(mats, axis=1, keepdims=True)
                start = 0
                for o, chunk_text in enumerate(texts):
                    cid = f'c-{d}-{o}'
                    chunk_hash = hashlib.sha256(chunk_text.encode('utf-8')).hexdigest()
                    conn.execute("INSERT INTO text_chunks(id, set_id, ordinal, text, text_hash, state) VALUES (?,?,?,?,?,'active')",
                                 (cid, sid, o, chunk_text, chunk_hash))
                    conn.execute("INSERT INTO chunk_spans(chunk_id, ordinal, page_id, page_start, page_end, chunk_start, chunk_end, page_text_hash) VALUES (?,0,?,?,?,0,?,?)",
                                 (cid, pid, start, start + len(chunk_text), len(chunk_text), digest))
                    conn.execute("INSERT INTO chunk_vectors(chunk_id, space_id, dim, vec) VALUES (?,?,?,?)",
                                 (cid, space, vec_dim, mats[o].astype('<f4').tobytes()))
                    actual_chunks += 1
                    start += len(chunk_text)
        qvec = rng.standard_normal(vec_dim).astype(np.float32)
        qvec /= np.linalg.norm(qvec)
        from src.vector_search import PreparedVectorQuery, scan_ranked_documents
        clear_coverage_cache()
        t0 = time.perf_counter()
        with closing(connect(lib / LIB_DB_NAME)) as conn:
            prepared = PreparedVectorQuery(
                query='bench', filters={'docType': '', 'tag': '', 'isbn': '', 'pubFrom': '', 'pubTo': '',
                                        'unknownYearOnly': False, 'timeFrom': '', 'timeTo': '', 'confirmedOnly': False},
                scope=None, allowed_doc_ids=None, index_kind='chunk', space_id=space, dimension=vec_dim,
                library_uuid=conn.execute('SELECT library_uuid FROM library_identity').fetchone()[0],
                status={'service': {}, 'coverage': {}},
                service_snapshot=None, embed_config=None, legacy_profile=None, db_epoch='bench-ep-1',
            )
            res = scan_ranked_documents(conn, prepared, qvec, max_docs=20)
            scan_ms = (time.perf_counter() - t0) * 1000.0
            passages = scan_ranked_documents(conn, prepared, qvec, rank_by='passage', max_docs=20)
            if (res['scannedUnits'] != actual_chunks or len(res['rankedDocs']) != min(20, docs)
                    or passages['scannedUnits'] != actual_chunks
                    or len(passages['rankedDocs']) != min(20, actual_chunks)
                    or any(passages['passageGroups'].values())):
                raise AssertionError('合成向量或来源范围无效，不能将空榜或不完整扫描作为性能样本。')
        report = {
            'chunks': actual_chunks,
            'dim': vec_dim,
            'blobMB': round(actual_chunks * vec_dim * 4 / (1024 * 1024), 2),
            'scanMs': round(scan_ms, 2),
            'scannedUnits': res['scannedUnits'],
            'topDocs': len(res['rankedDocs']),
            'passageScanMs': round(passages['scanMs'], 2),
            'topPassages': len(passages['rankedDocs']),
            'passageSourceDocs': passages['matchedDocsTotal'],
        }
        if compare_acceleration:
            report['acceleration'] = _compare_acceleration(lib, prepared, rng, actual_chunks, repeats)
        return report


def main() -> int:
    parser = argparse.ArgumentParser(description='Isolated synthetic historical Chinese vector retrieval evaluator.')
    parser.add_argument('--chunk-size', type=int, default=400)
    parser.add_argument('--overlap', type=int, default=60)
    parser.add_argument('--dim', type=int, default=256)
    parser.add_argument('--compare-chunk-sizes', action='store_true', help='Also compare 124/15, 400/60, and 800/100.')
    parser.add_argument('--scale-chunks', type=int, default=0, help='Optional disk-scale linear scan benchmark chunk count.')
    parser.add_argument('--scale-dim', type=int, default=1024)
    parser.add_argument('--compare-acceleration', action='store_true',
                        help='Build and verify a local index, then compare fast and exact passage rankings.')
    parser.add_argument('--scale-repeats', type=int, default=5, help='Warm query pairs after the first comparison.')
    parser.add_argument('--out', type=Path, default=None)
    args = parser.parse_args()
    if args.compare_acceleration and (args.scale_chunks < 1 or args.scale_repeats < 1):
        parser.error('--compare-acceleration needs positive --scale-chunks and --scale-repeats.')

    if args.compare_chunk_sizes:
        report: dict[str, Any] = {
            'chunkSizeComparison': {
                f'{sz}/{ov}': run_eval(chunk_size=sz, overlap=ov, dim=args.dim)
                for sz, ov in ((124, 15), (400, 60), (800, 100))
            }
        }
    else:
        report = run_eval(chunk_size=args.chunk_size, overlap=args.overlap, dim=args.dim)

    if args.scale_chunks > 0:
        report['scaleBench'] = run_scale_bench(args.scale_chunks, args.scale_dim,
                                               compare_acceleration=args.compare_acceleration,
                                               repeats=args.scale_repeats)

    payload = json.dumps(report, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload, encoding='utf-8')
    else:
        sys.stdout.reconfigure(encoding='utf-8')
        print(payload)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
