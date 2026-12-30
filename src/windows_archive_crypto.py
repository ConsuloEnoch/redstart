"""AES-256-GCM authenticated records using Windows CNG."""
from __future__ import annotations

import ctypes as ct
import os


Dword=ct.c_uint32
Ptr=ct.c_void_p


class CipherInfo(ct.Structure):
    _fields_ = [
        ("cbSize",Dword),("dwInfoVersion",Dword),
        ("pbNonce",Ptr),("cbNonce",Dword),("pbAuthData",Ptr),("cbAuthData",Dword),
        ("pbTag",Ptr),("cbTag",Dword),("pbMacContext",Ptr),("cbMacContext",Dword),
        ("cbAAD",Dword),("cbData",ct.c_uint64),("dwFlags",Dword),
    ]


def available() -> bool:
    return os.name=="nt"


class AesGcm:
    def __init__(self, secret: bytes):
        if not available() or len(secret)!=32:
            raise ValueError("本机归档需要 Windows CNG 与 256 位归档密钥")
        self.dll=ct.WinDLL("bcrypt.dll")
        self.algorithm=Ptr()
        self.key=Ptr()
        self._bind("BCryptOpenAlgorithmProvider",ct.POINTER(Ptr),ct.c_wchar_p,ct.c_wchar_p,Dword)
        self._bind("BCryptSetProperty",Ptr,ct.c_wchar_p,Ptr,Dword,Dword)
        self._bind("BCryptGetProperty",Ptr,ct.c_wchar_p,Ptr,Dword,ct.POINTER(Dword),Dword)
        self._bind("BCryptGenerateSymmetricKey",Ptr,ct.POINTER(Ptr),Ptr,Dword,Ptr,Dword,Dword)
        self._bind("BCryptDestroyKey",Ptr)
        self._bind("BCryptCloseAlgorithmProvider",Ptr,Dword)
        for name in ("BCryptEncrypt","BCryptDecrypt"):
            self._bind(name,Ptr,Ptr,Dword,Ptr,Ptr,Dword,Ptr,Dword,ct.POINTER(Dword),Dword)
        try:
            self._call("BCryptOpenAlgorithmProvider",ct.byref(self.algorithm),"AES",None,0)
            mode=ct.create_unicode_buffer("ChainingModeGCM")
            self._call("BCryptSetProperty",self.algorithm,"ChainingMode",mode,ct.sizeof(mode),0)
            length, transferred=Dword(),Dword()
            self._call("BCryptGetProperty",self.algorithm,"ObjectLength",ct.byref(length),4,ct.byref(transferred),0)
            self.key_memory=ct.create_string_buffer(length.value)
            secret_buffer=ct.create_string_buffer(secret,32)
            try:
                self._call("BCryptGenerateSymmetricKey",self.algorithm,ct.byref(self.key),self.key_memory,
                           length.value,secret_buffer,32,0)
            finally:
                ct.memset(secret_buffer,0,32)
        except BaseException:
            self.close()
            raise

    def _bind(self, name, *types):
        method=getattr(self.dll,name)
        method.argtypes=list(types)
        method.restype=ct.c_long

    def _call(self, name, *args):
        status=getattr(self.dll,name)(*args)
        if status<0:
            raise ValueError(f"本机归档加解密或认证失败（{status & 0xffffffff:08x}）")

    def _transform(self,data,nonce,aad,tag=None):
        source=ct.create_string_buffer(data)
        nonce_buffer=ct.create_string_buffer(nonce)
        aad_buffer=ct.create_string_buffer(aad)
        tag_buffer=ct.create_string_buffer(tag,16) if tag is not None else ct.create_string_buffer(16)
        info=CipherInfo()
        info.cbSize,info.dwInfoVersion=ct.sizeof(info),1
        info.pbNonce,info.cbNonce=ct.addressof(nonce_buffer),len(nonce)
        info.pbAuthData,info.cbAuthData=ct.addressof(aad_buffer),len(aad)
        info.pbTag,info.cbTag=ct.addressof(tag_buffer),16
        dest, size=ct.create_string_buffer(max(1,len(data))),Dword()
        self._call("BCryptDecrypt" if tag is not None else "BCryptEncrypt",self.key,source,len(data),
                   ct.byref(info),None,0,dest,len(data),ct.byref(size),0)
        if size.value!=len(data):
            raise ValueError("归档记录长度不符")
        return dest.raw[:size.value],tag_buffer.raw

    def encrypt(self,data,nonce,aad):
        return self._transform(data,nonce,aad)

    def decrypt(self,data,nonce,aad,tag):
        return self._transform(data,nonce,aad,tag)[0]

    def close(self):
        if self.key:
            self.dll.BCryptDestroyKey(self.key)
            self.key=Ptr()
        if self.algorithm:
            self.dll.BCryptCloseAlgorithmProvider(self.algorithm,0)
            self.algorithm=Ptr()

    def __enter__(self):
        return self

    def __exit__(self,*_):
        self.close()
