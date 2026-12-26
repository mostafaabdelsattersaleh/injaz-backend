from datetime import datetime
from typing import Optional
from pydantic import BaseModel, EmailStr, Field, ConfigDict


# --- المستخدمون والمصادقة ---
class UserCreate(BaseModel):
    username: str = Field(..., min_length=2, max_length=50)
    email: EmailStr
    password: str = Field(..., min_length=6)


class UserLogin(BaseModel):
    identifier: str  # يقبل البريد الإلكتروني أو اسم المستخدم
    password: str


class UserOut(BaseModel):
    id: int
    username: str
    email: str

    model_config = ConfigDict(from_attributes=True)


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    user: UserOut


# --- التصنيفات الفرعية الملوّنة ---
class SubcategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    category: str = Field(..., pattern="^(daily|weekly|monthly)$")
    color: str = Field(default="#6366f1", max_length=20)


class SubcategoryUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    category: Optional[str] = Field(None, pattern="^(daily|weekly|monthly)$")
    color: Optional[str] = Field(None, max_length=20)


class SubcategoryOut(BaseModel):
    id: int
    name: str
    category: str
    color: str

    model_config = ConfigDict(from_attributes=True)


# --- المهام ---
class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    category: str = Field(..., pattern="^(daily|weekly|monthly)$")
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_enabled: bool = False
    notes: Optional[str] = None
    is_completed: bool = False


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    category: Optional[str] = Field(None, pattern="^(daily|weekly|monthly)$")
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_enabled: Optional[bool] = None
    notes: Optional[str] = None
    is_completed: Optional[bool] = None


class TaskOut(BaseModel):
    id: int
    title: str
    category: str
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_enabled: bool
    notes: Optional[str] = None
    is_completed: bool
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)