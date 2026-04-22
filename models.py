from typing import Any, Optional

from pydantic import BaseModel


class IncomingMessage(BaseModel):
    type: str
    data: Optional[Any] = None


class OutgoingMessage(BaseModel):
    type: str
    model_config = {"extra": "allow"}
