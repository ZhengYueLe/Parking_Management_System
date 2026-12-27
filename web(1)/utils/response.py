# -*- coding: utf-8 -*-
"""统一响应封装：HTTP 恒为 200，业务错误由 code 体现，绝不 500 白屏。"""

from typing import Any
from fastapi.responses import JSONResponse

CODE_OK = 0
CODE_BAD_REQUEST = 400
CODE_NOT_FOUND = 404
CODE_SERVER_ERROR = 500


def ok(data: Any = None, msg: str = "ok") -> JSONResponse:
    return JSONResponse({"code": CODE_OK, "msg": msg, "data": data})


def fail(msg: str, code: int = CODE_BAD_REQUEST, data: Any = None) -> JSONResponse:
    return JSONResponse({"code": code, "msg": msg, "data": data})
