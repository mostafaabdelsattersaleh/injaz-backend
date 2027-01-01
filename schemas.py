from datetime import datetime, date as dt_date
from typing import Optional, List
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


class ForgotPasswordRequest(BaseModel):
    email: EmailStr


class ForgotPasswordResponse(BaseModel):
    message: str
    email_sent: bool = False
    reset_token: Optional[str] = None  # يُرجع مؤقتاً فقط عند عدم ضبط إعدادات SMTP


class ResetPasswordRequest(BaseModel):
    token: str = Field(..., min_length=4, max_length=100)
    new_password: str = Field(..., min_length=6)
    email: Optional[EmailStr] = None


# --- التصنيفات الفرعية العامة الملوّنة ---
class SubcategoryCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=100)
    category: Optional[str] = Field(default="all", max_length=20)
    color: str = Field(default="#6366f1", max_length=20)


class SubcategoryUpdate(BaseModel):
    name: Optional[str] = Field(None, min_length=1, max_length=100)
    category: Optional[str] = Field(None, max_length=20)
    color: Optional[str] = Field(None, max_length=20)


class SubcategoryOut(BaseModel):
    id: int
    name: str
    category: Optional[str] = "all"
    color: str

    model_config = ConfigDict(from_attributes=True)


# --- المهام وسجل الحالة ---
class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1, max_length=255)
    category: str = Field(..., pattern="^(daily|weekly|monthly|general)$")
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_day: Optional[str] = Field(None, max_length=50)
    alarm_enabled: bool = False
    notes: Optional[str] = None
    is_completed: bool = False


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(None, min_length=1, max_length=255)
    category: Optional[str] = Field(None, pattern="^(daily|weekly|monthly|general)$")
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_day: Optional[str] = Field(None, max_length=50)
    alarm_enabled: Optional[bool] = None
    notes: Optional[str] = None
    is_completed: Optional[bool] = None


class TaskStatusUpdate(BaseModel):
    status: Optional[str] = None  # "completed", "missed", "pending", أو None للتراجع
    log_date: Optional[dt_date] = None
    date: Optional[dt_date] = None  # اسم بديل لدعم أي صيغة يرسلها الفرونت إند


class TaskOut(BaseModel):
    id: int
    title: str
    category: str
    subcategory_id: Optional[int] = None
    task_time: Optional[str] = None
    alarm_day: Optional[str] = None
    alarm_enabled: bool
    notes: Optional[str] = None
    is_completed: bool
    today_status: Optional[str] = None  # "completed", "missed", أو None
    status: Optional[str] = None        # مطابق لـ today_status لتوافق أوسع مع الواجهة
    created_at: Optional[datetime] = None

    model_config = ConfigDict(from_attributes=True)


# --- مؤشر الأداء والإحصائيات ---
class TaskStatOut(BaseModel):
    task_id: int
    title: str
    category: str
    subcategory_id: Optional[int] = None
    completed: int
    missed: int
    total: int
    percentage: float


class StatsResponse(BaseModel):
    period: str
    start_date: dt_date
    end_date: dt_date
    period_days: int
    total_completed: int
    total_missed: int
    total_expected: int
    overall_percentage: float
    tasks: List[TaskStatOut]
