"""Synthetic fixture and process-tree sampler for bench-desktop-startup.mjs."""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sys

import psutil


def seed(path: Path, count: int) -> str:
    # Refuse to open or modify any existing library, even a previously seeded one.
    path.mkdir(parents=True, exist_ok=False)
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from src import db, repo
    from src.textnorm import prepare_for_index

    with closing(db.init_library(path)[0]) as conn, conn:
        for i in range(1, count + 1):
            title = f"启动测试合成日报第{i}期"
            body = f"{title}。铁路筹款与河道整治。"
            norm, tokens = prepare_for_index(body)
            data = body.encode("utf-8")
            source = f"storage/originals/paper-{i}.txt"
            (path / source).write_bytes(data)
            doc = repo.create_document(conn, title)
            file = repo.add_file(conn, doc, "source", source, ".txt", hashlib.sha256(data).hexdigest())
            repo.ensure_page_placeholder(conn, doc, 1, file)
            page = conn.execute("SELECT id FROM pages WHERE document_id=?", (doc,)).fetchone()[0]
            repo.fill_page(conn, page, text=body, norm=norm, seg=tokens, engine="synthetic", conf=1.0)
            repo.update_document_status(conn, doc)
        return conn.execute("SELECT library_uuid FROM library_identity").fetchone()[0]


def snapshot(root: psutil.Process, detailed: bool) -> dict:
    # The observer and Playwright are siblings of the app, outside this subtree.
    rows = []
    for proc in [root, *root.children(recursive=True)]:
        try:
            mem = proc.memory_full_info() if detailed else proc.memory_info()
            row = dict(private=mem.private, workingSet=mem.rss)
            if detailed:
                row["uniqueResident"] = mem.uss
                name = proc.name().lower()
                if proc == root:
                    row["role"] = "main"
                elif name == "shiliao-sidecar.exe":
                    row["role"] = "sidecar"
                else:
                    row["role"] = next((x[7:] for x in proc.cmdline() if x.startswith("--type=")), "other")
            rows.append(row)
        except psutil.NoSuchProcess:
            if proc == root:
                raise
    result = {key: sum(row[key] for row in rows) for key in rows[0] if key != "role"}
    result["processes"] = len(rows)
    if detailed:
        result["breakdown"] = rows
    return result


if __name__ == "__main__":
    if sys.argv[1] == "seed":
        print(seed(Path(sys.argv[2]), int(sys.argv[3])))
    elif sys.argv[1] == "watch":
        print("ready", flush=True)
        pid = sys.stdin.readline()
        if pid:
            app = psutil.Process(int(pid))
            for request in sys.stdin:
                print(json.dumps(snapshot(app, request.strip() == "detail")), flush=True)
