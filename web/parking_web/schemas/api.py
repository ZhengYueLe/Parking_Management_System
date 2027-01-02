# -*- coding: utf-8 -*-
"""REST 请求体 Pydantic 模型。"""

from typing import Any, Dict, Optional
from pydantic import BaseModel, Field


class CommandBody(BaseModel):
    service_id: str = Field(..., description="物模型服务 ID")
    command_name: str = Field(..., description="物模型命令名")
    paras: Dict[str, Any] = Field(default_factory=dict, description="命令参数")


class WhitelistBody(BaseModel):
    plate_number: str = Field(..., description="车牌号")
    owner_name: str = Field(default="", description="车主")
    note: str = Field(default="", description="备注")


class DemoEventBody(BaseModel):
    kind: str = Field(..., description="plate|exit|fire|smoke|illegal|clear|spots|light|access_auth")
    plate: Optional[str] = None
    owner: Optional[str] = None
    authorized: Optional[bool] = None
    value: Optional[int] = None
    status: Optional[str] = None
    snapshot: Optional[str] = None
