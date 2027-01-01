import os
import secrets
import smtplib
from email.message import EmailMessage
from datetime import datetime, date as dt_date, timedelta, timezone
from typing import List, Optional

from fastapi import FastAPI, Depends, HTTPException, Query, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import or_, inspect, text

import models
import schemas
from database import engine, get_db
from auth import hash_password, verify_password, create_access_token, get_current_user


def run_auto_migrations():
    """
    إنشاء الجداول الجديدة (مثل task_logs) وإضافة الأعمدة الجديدة تلقائياً
    دون فقدان أي بيانات موجودة حالياً في قاعدة بيانات MySQL.
    """
    models.Base.metadata.create_all(bind=engine)

    inspector = inspect(engine)
    existing_tables = inspector.get_table_names()

    with engine.begin() as conn:
        if "users" in existing_tables:
            user_cols = {col["name"] for col in inspector.get_columns("users")}
            if "reset_token" not in user_cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN reset_token VARCHAR(100) NULL"))
            if "reset_token_expires" not in user_cols:
                conn.execute(text("ALTER TABLE users ADD COLUMN reset_token_expires DATETIME NULL"))

        if "tasks" in existing_tables:
            task_cols = {col["name"] for col in inspector.get_columns("tasks")}
            if "alarm_day" not in task_cols:
                conn.execute(text("ALTER TABLE tasks ADD COLUMN alarm_day VARCHAR(50) NULL"))
            if "status" not in task_cols:
                conn.execute(text("ALTER TABLE tasks ADD COLUMN status VARCHAR(20) NULL"))
                conn.execute(
                    text("UPDATE tasks SET status = 'completed' WHERE is_completed = 1 AND status IS NULL")
                )

        if "subcategories" in existing_tables and engine.dialect.name == "mysql":
            try:
                conn.execute(
                    text("ALTER TABLE subcategories MODIFY COLUMN category VARCHAR(20) NULL DEFAULT 'all'")
                )
            except Exception as exc:
                print(f"Migration notice (subcategories.category): {exc}")


# تنفيذ الترقية الآمنة عند تشغيل السيرفر
run_auto_migrations()

app = FastAPI(title="Injaz Task Manager API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # يمكنك حصره لاحقاً على https://cs55ai.com
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DEFAULT_SUBCATEGORIES = [
    {"name": "جانب ديني", "category": "all", "color": "#10b981"},
    {"name": "عمل ودراسة", "category": "all", "color": "#6366f1"},
    {"name": "صحة ورياضة", "category": "all", "color": "#f59e0b"},
    {"name": "تطوير مهارات", "category": "all", "color": "#3b82f6"},
    {"name": "تخطيط ومراجعة", "category": "all", "color": "#ec4899"},
]


# ================== دوال مساعدة ==================
def utc_now_naive() -> datetime:
    """توقيت UTC بدون tzinfo لتجنب أخطاء المقارنة مع MySQL DATETIME"""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def get_week_bounds(target_date: dt_date):
    """بداية ونهاية الأسبوع (السبت إلى الجمعة)"""
    days_since_saturday = (target_date.weekday() + 2) % 7
    week_start = target_date - timedelta(days=days_since_saturday)
    week_end = week_start + timedelta(days=6)
    return week_start, week_end


def get_month_bounds(target_date: dt_date):
    """بداية ونهاية الشهر الميلادي"""
    month_start = target_date.replace(day=1)
    if target_date.month == 12:
        next_month = dt_date(target_date.year + 1, 1, 1)
    else:
        next_month = dt_date(target_date.year, target_date.month + 1, 1)
    month_end = next_month - timedelta(days=1)
    return month_start, month_end


def send_reset_email(to_email: str, reset_code: str) -> bool:
    """
    دالة جاهزة لإرسال بريد إعادة تعيين كلمة المرور عبر SMTP.
    تعمل تلقائياً عند إضافة متغيرات SMTP_HOST و SMTP_USER و SMTP_PASSWORD في Render.
    """
    smtp_host = os.getenv("SMTP_HOST")
    smtp_port = int(os.getenv("SMTP_PORT", "587"))
    smtp_user = os.getenv("SMTP_USER")
    smtp_password = os.getenv("SMTP_PASSWORD")
    smtp_from = os.getenv("SMTP_FROM", smtp_user)

    if not (smtp_host and smtp_user and smtp_password):
        return False

    msg = EmailMessage()
    msg["Subject"] = "رمز إعادة تعيين كلمة المرور - منصة إنجاز"
    msg["From"] = smtp_from
    msg["To"] = to_email
    msg.set_content(
        f"مرحباً،\n\n"
        f"رمز إعادة تعيين كلمة المرور الخاص بحسابك في منصة إنجاز هو:\n\n"
        f"{reset_code}\n\n"
        f"هذا الرمز صالح لمدة 15 دقيقة فقط.\n"
        f"إذا لم تطلب تغيير كلمة المرور، يمكنك تجاهل هذه الرسالة."
    )

    if smtp_port == 465:
        with smtplib.SMTP_SSL(smtp_host, smtp_port, timeout=10) as server:
            server.login(smtp_user, smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(smtp_host, smtp_port, timeout=10) as server:
            server.starttls()
            server.login(smtp_user, smtp_password)
            server.send_message(msg)

    return True


def serialize_task(task: models.Task, resolved_status: Optional[str]) -> dict:
    """توحيد شكل المهمة المُرجَعة مع حالة اليوم/الفترة الحالية"""
    return {
        "id": task.id,
        "title": task.title,
        "category": task.category,
        "subcategory_id": task.subcategory_id,
        "task_time": task.task_time,
        "alarm_day": task.alarm_day,
        "alarm_enabled": task.alarm_enabled,
        "notes": task.notes,
        "is_completed": resolved_status == "completed",
        "today_status": resolved_status,
        "status": resolved_status,
        "created_at": task.created_at,
    }


def resolve_task_status_for_date(
    task: models.Task,
    target_date: dt_date,
    db: Session,
) -> Optional[str]:
    """حساب حالة المهمة حسب نوع القسم (يومي، أسبوعي، شهري، أو هدف عام)"""
    if task.category == "general":
        if task.status in ("completed", "missed"):
            return task.status
        return "completed" if task.is_completed else None

    if task.category == "daily":
        log = (
            db.query(models.TaskLog)
            .filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date == target_date,
            )
            .first()
        )
        return log.status if log else None

    if task.category == "weekly":
        week_start, week_end = get_week_bounds(target_date)
        log = (
            db.query(models.TaskLog)
            .filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date >= week_start,
                models.TaskLog.log_date <= week_end,
            )
            .order_by(models.TaskLog.log_date.desc(), models.TaskLog.id.desc())
            .first()
        )
        return log.status if log else None

    if task.category == "monthly":
        month_start, month_end = get_month_bounds(target_date)
        log = (
            db.query(models.TaskLog)
            .filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date >= month_start,
                models.TaskLog.log_date <= month_end,
            )
            .order_by(models.TaskLog.log_date.desc(), models.TaskLog.id.desc())
            .first()
        )
        return log.status if log else None

    return task.status


def apply_task_status(
    task: models.Task,
    new_status: Optional[str],
    target_date: dt_date,
    db: Session,
) -> dict:
    """تحديث حالة المهمة وحفظ السجل في task_logs دون حذف سجلات الأيام السابقة"""
    normalized = None if new_status in (None, "", "pending") else new_status.strip().lower()
    if normalized not in (None, "completed", "missed"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="الحالة غير صالحة؛ القيم المسموحة هي completed أو missed أو pending",
        )

    if normalized is None:
        # التراجع عن حالة الفترة/اليوم الحالي فقط دون المساس بالأيام السابقة
        if task.category == "weekly":
            week_start, week_end = get_week_bounds(target_date)
            db.query(models.TaskLog).filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date >= week_start,
                models.TaskLog.log_date <= week_end,
            ).delete(synchronize_session=False)
        elif task.category == "monthly":
            month_start, month_end = get_month_bounds(target_date)
            db.query(models.TaskLog).filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date >= month_start,
                models.TaskLog.log_date <= month_end,
            ).delete(synchronize_session=False)
        else:
            db.query(models.TaskLog).filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date == target_date,
            ).delete(synchronize_session=False)

        task.status = None
        task.is_completed = False
    else:
        existing_log = (
            db.query(models.TaskLog)
            .filter(
                models.TaskLog.task_id == task.id,
                models.TaskLog.log_date == target_date,
            )
            .first()
        )
        if existing_log:
            existing_log.status = normalized
        else:
            db.add(
                models.TaskLog(
                    task_id=task.id,
                    user_id=task.user_id,
                    log_date=target_date,
                    status=normalized,
                )
            )
        task.status = normalized
        task.is_completed = normalized == "completed"

    db.commit()
    db.refresh(task)
    return serialize_task(task, normalized)


@app.get("/")
def health_check():
    return {"status": "ok", "message": "Injaz Backend is running"}


# ================== المصادقة (Auth) ==================
@app.post("/api/auth/register", response_model=schemas.TokenResponse, status_code=status.HTTP_201_CREATED)
def register(payload: schemas.UserCreate, db: Session = Depends(get_db)):
    existing = db.query(models.User).filter(
        or_(models.User.email == payload.email.lower(), models.User.username == payload.username.strip())
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="البريد الإلكتروني أو اسم المستخدم مسجل بالفعل",
        )

    user = models.User(
        username=payload.username.strip(),
        email=payload.email.lower(),
        hashed_password=hash_password(payload.password),
    )
    db.add(user)
    db.commit()
    db.refresh(user)

    for sub in DEFAULT_SUBCATEGORIES:
        db.add(models.Subcategory(user_id=user.id, **sub))
    db.commit()

    token = create_access_token(user.id)
    return {"access_token": token, "token_type": "bearer", "user": user}


@app.post("/api/auth/login", response_model=schemas.TokenResponse)
def login(payload: schemas.UserLogin, db: Session = Depends(get_db)):
    ident = payload.identifier.strip()
    user = db.query(models.User).filter(
        or_(models.User.email == ident.lower(), models.User.username == ident)
    ).first()

    if not user or not verify_password(payload.password, user.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="بيانات الدخول غير صحيحة",
        )

    token = create_access_token(user.id)
    return {"access_token": token, "token_type": "bearer", "user": user}


@app.get("/api/auth/me", response_model=schemas.UserOut)
def get_me(current_user: models.User = Depends(get_current_user)):
    return current_user


@app.post("/api/auth/forgot-password", response_model=schemas.ForgotPasswordResponse)
def forgot_password(payload: schemas.ForgotPasswordRequest, db: Session = Depends(get_db)):
    user = db.query(models.User).filter(models.User.email == payload.email.lower()).first()
    if not user:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="لا يوجد حساب مسجل بهذا البريد الإلكتروني",
        )

    # توليد رمز مؤقت من 6 أرقام صالح لمدة 15 دقيقة
    reset_code = f"{secrets.randbelow(900000) + 100000}"
    user.reset_token = reset_code
    user.reset_token_expires = utc_now_naive() + timedelta(minutes=15)
    db.commit()

    try:
        email_sent = send_reset_email(user.email, reset_code)
    except Exception as exc:
        print(f"SMTP Error: {exc}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="تعذر إرسال البريد الإلكتروني، يرجى التحقق من إعدادات SMTP",
        )

    if email_sent:
        return {
            "message": "تم إرسال رمز إعادة التعيين إلى بريدك الإلكتروني بنجاح",
            "email_sent": True,
            "reset_token": None,
        }

    # إرجاع الرمز مؤقتاً عند عدم ضبط إعدادات SMTP في Render
    return {
        "message": "تم إنشاء رمز إعادة التعيين بنجاح (إعدادات SMTP غير مفعلة حالياً)",
        "email_sent": False,
        "reset_token": reset_code,
    }


@app.post("/api/auth/reset-password")
def reset_password(payload: schemas.ResetPasswordRequest, db: Session = Depends(get_db)):
    query = db.query(models.User).filter(models.User.reset_token == payload.token.strip())
    if payload.email:
        query = query.filter(models.User.email == payload.email.lower())

    user = query.first()
    if not user or not user.reset_token_expires:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="رمز إعادة التعيين غير صحيح",
        )

    expires_at = user.reset_token_expires.replace(tzinfo=None)
    if expires_at < utc_now_naive():
        user.reset_token = None
        user.reset_token_expires = None
        db.commit()
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="انتهت صلاحية رمز إعادة التعيين، يرجى طلب رمز جديد",
        )

    user.hashed_password = hash_password(payload.new_password)
    user.reset_token = None
    user.reset_token_expires = None
    db.commit()

    return {"message": "تم تغيير كلمة المرور بنجاح، يمكنك تسجيل الدخول الآن"}


# ================== التصنيفات الفرعية العامة (Subcategories) ==================
@app.get("/api/subcategories", response_model=List[schemas.SubcategoryOut])
def list_subcategories(
    category: Optional[str] = None,  # يُستقبل للتوافق فقط ويتم تجاهل الفلترة به
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    return (
        db.query(models.Subcategory)
        .filter(models.Subcategory.user_id == current_user.id)
        .order_by(models.Subcategory.id.asc())
        .all()
    )


@app.post("/api/subcategories", response_model=schemas.SubcategoryOut, status_code=status.HTTP_201_CREATED)
def create_subcategory(
    payload: schemas.SubcategoryCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    sub = models.Subcategory(
        user_id=current_user.id,
        name=payload.name.strip(),
        category=payload.category or "all",
        color=payload.color,
    )
    db.add(sub)
    db.commit()
    db.refresh(sub)
    return sub


@app.put("/api/subcategories/{sub_id}", response_model=schemas.SubcategoryOut)
def update_subcategory(
    sub_id: int,
    payload: schemas.SubcategoryUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    sub = db.query(models.Subcategory).filter(
        models.Subcategory.id == sub_id,
        models.Subcategory.user_id == current_user.id,
    ).first()
    if not sub:
        raise HTTPException(status_code=404, detail="التصنيف غير موجود")

    for key, value in payload.model_dump(exclude_unset=True).items():
        setattr(sub, key, value.strip() if isinstance(value, str) else value)

    db.commit()
    db.refresh(sub)
    return sub


@app.delete("/api/subcategories/{sub_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_subcategory(
    sub_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    sub = db.query(models.Subcategory).filter(
        models.Subcategory.id == sub_id,
        models.Subcategory.user_id == current_user.id,
    ).first()
    if not sub:
        raise HTTPException(status_code=404, detail="التصنيف غير موجود")

    # فك ارتباط المهام بهذا التصنيف (SET NULL) قبل حذفه
    db.query(models.Task).filter(
        models.Task.subcategory_id == sub_id,
        models.Task.user_id == current_user.id,
    ).update({models.Task.subcategory_id: None}, synchronize_session=False)

    db.delete(sub)
    db.commit()
    return None


# ================== المهام (Tasks) ==================
@app.get("/api/tasks", response_model=List[schemas.TaskOut])
def list_tasks(
    category: Optional[str] = None,
    date: Optional[dt_date] = Query(default=None, description="التاريخ المحلي بصيغة YYYY-MM-DD"),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    target_date = date or dt_date.today()

    query = db.query(models.Task).filter(models.Task.user_id == current_user.id)
    if category:
        query = query.filter(models.Task.category == category)
    tasks = query.order_by(models.Task.created_at.desc()).all()

    if not tasks:
        return []

    # جلب سجلات اليوم والشهر الحالي دفعة واحدة لتحسين الأداء
    month_start, month_end = get_month_bounds(target_date)
    week_start, week_end = get_week_bounds(target_date)
    min_date = min(month_start, week_start)
    max_date = max(month_end, week_end)

    logs = (
        db.query(models.TaskLog)
        .filter(
            models.TaskLog.user_id == current_user.id,
            models.TaskLog.log_date >= min_date,
            models.TaskLog.log_date <= max_date,
        )
        .order_by(models.TaskLog.log_date.desc(), models.TaskLog.id.desc())
        .all()
    )

    daily_map = {}
    weekly_map = {}
    monthly_map = {}
    for log in logs:
        if log.log_date == target_date and log.task_id not in daily_map:
            daily_map[log.task_id] = log.status
        if week_start <= log.log_date <= week_end and log.task_id not in weekly_map:
            weekly_map[log.task_id] = log.status
        if month_start <= log.log_date <= month_end and log.task_id not in monthly_map:
            monthly_map[log.task_id] = log.status

    results = []
    for task in tasks:
        if task.category == "daily":
            resolved = daily_map.get(task.id)
        elif task.category == "weekly":
            resolved = weekly_map.get(task.id)
        elif task.category == "monthly":
            resolved = monthly_map.get(task.id)
        else:  # general (هدف عام يُنفذ مرة واحدة)
            resolved = task.status if task.status in ("completed", "missed") else ("completed" if task.is_completed else None)

        results.append(serialize_task(task, resolved))

    return results


@app.post("/api/tasks", response_model=schemas.TaskOut, status_code=status.HTTP_201_CREATED)
def create_task(
    payload: schemas.TaskCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    if payload.subcategory_id is not None:
        sub = db.query(models.Subcategory).filter(
            models.Subcategory.id == payload.subcategory_id,
            models.Subcategory.user_id == current_user.id,
        ).first()
        if not sub:
            raise HTTPException(status_code=400, detail="التصنيف الفرعي غير صالح")

    initial_status = "completed" if payload.is_completed else None
    task = models.Task(
        user_id=current_user.id,
        status=initial_status,
        **payload.model_dump(),
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    if payload.is_completed:
        db.add(
            models.TaskLog(
                task_id=task.id,
                user_id=current_user.id,
                log_date=dt_date.today(),
                status="completed",
            )
        )
        db.commit()

    return serialize_task(task, initial_status)


@app.put("/api/tasks/{task_id}", response_model=schemas.TaskOut)
def update_task(
    task_id: int,
    payload: schemas.TaskUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.user_id == current_user.id,
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة")

    updates = payload.model_dump(exclude_unset=True)
    if "subcategory_id" in updates and updates["subcategory_id"] is not None:
        sub = db.query(models.Subcategory).filter(
            models.Subcategory.id == updates["subcategory_id"],
            models.Subcategory.user_id == current_user.id,
        ).first()
        if not sub:
            raise HTTPException(status_code=400, detail="التصنيف الفرعي غير صالح")

    for key, value in updates.items():
        setattr(task, key, value)

    if "is_completed" in updates:
        task.status = "completed" if updates["is_completed"] else None

    db.commit()
    db.refresh(task)

    resolved = resolve_task_status_for_date(task, dt_date.today(), db)
    return serialize_task(task, resolved)


@app.patch("/api/tasks/{task_id}/status", response_model=schemas.TaskOut)
def update_task_status(
    task_id: int,
    payload: schemas.TaskStatusUpdate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.user_id == current_user.id,
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة")

    target_date = payload.log_date or payload.date or dt_date.today()
    return apply_task_status(task, payload.status, target_date, db)


@app.patch("/api/tasks/{task_id}/toggle", response_model=schemas.TaskOut)
def toggle_task(
    task_id: int,
    date: Optional[dt_date] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.user_id == current_user.id,
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة")

    target_date = date or dt_date.today()
    current_status = resolve_task_status_for_date(task, target_date, db)
    next_status = None if current_status == "completed" else "completed"
    return apply_task_status(task, next_status, target_date, db)


@app.delete("/api/tasks/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    task = db.query(models.Task).filter(
        models.Task.id == task_id,
        models.Task.user_id == current_user.id,
    ).first()
    if not task:
        raise HTTPException(status_code=404, detail="المهمة غير موجودة")

    # حذف سجلات المهمة صراحةً قبل حذف المهمة لضمان التوافق مع كل محركات MySQL
    db.query(models.TaskLog).filter(
        models.TaskLog.task_id == task.id,
        models.TaskLog.user_id == current_user.id,
    ).delete(synchronize_session=False)

    db.delete(task)
    db.commit()
    return None


# ================== مؤشر الأداء والإحصائيات (Stats) ==================
PERIOD_DAYS_MAP = {
    "weekly": 7,
    "monthly": 30,
    "quarterly": 90,
    "yearly": 365,
}

WEEKLY_EXPECTED_MAP = {
    "weekly": 1,
    "monthly": 4,
    "quarterly": 13,
    "yearly": 52,
}

MONTHLY_EXPECTED_MAP = {
    "weekly": 1,
    "monthly": 1,
    "quarterly": 3,
    "yearly": 12,
}


@app.get("/api/stats", response_model=schemas.StatsResponse)
def get_stats(
    period: str = Query(default="monthly", pattern="^(weekly|monthly|quarterly|yearly)$"),
    date: Optional[dt_date] = Query(default=None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    end_date = date or dt_date.today()
    period_days = PERIOD_DAYS_MAP[period]
    start_date = end_date - timedelta(days=period_days - 1)

    tasks = (
        db.query(models.Task)
        .filter(models.Task.user_id == current_user.id)
        .order_by(models.Task.id.asc())
        .all()
    )

    logs = (
        db.query(models.TaskLog)
        .filter(
            models.TaskLog.user_id == current_user.id,
            models.TaskLog.log_date >= start_date,
            models.TaskLog.log_date <= end_date,
        )
        .all()
    )

    completed_counts = {}
    missed_counts = {}
    for log in logs:
        if log.status == "completed":
            completed_counts[log.task_id] = completed_counts.get(log.task_id, 0) + 1
        elif log.status == "missed":
            missed_counts[log.task_id] = missed_counts.get(log.task_id, 0) + 1

    task_stats = []
    total_completed_sum = 0
    total_missed_sum = 0
    total_expected_sum = 0
    capped_completed_sum = 0

    for task in tasks:
        if task.category == "daily":
            expected = period_days
            completed = completed_counts.get(task.id, 0)
            missed = missed_counts.get(task.id, 0)
        elif task.category == "weekly":
            expected = WEEKLY_EXPECTED_MAP[period]
            completed = completed_counts.get(task.id, 0)
            missed = missed_counts.get(task.id, 0)
        elif task.category == "monthly":
            expected = MONTHLY_EXPECTED_MAP[period]
            completed = completed_counts.get(task.id, 0)
            missed = missed_counts.get(task.id, 0)
        else:  # general (هدف عام يُنفذ مرة واحدة)
            expected = 1
            is_done = task.is_completed or task.status == "completed" or completed_counts.get(task.id, 0) > 0
            completed = 1 if is_done else 0
            missed = 1 if (not is_done and (task.status == "missed" or missed_counts.get(task.id, 0) > 0)) else 0

        pct = round(min(100.0, (completed / expected) * 100), 1) if expected > 0 else 0.0

        task_stats.append(
            {
                "task_id": task.id,
                "title": task.title,
                "category": task.category,
                "subcategory_id": task.subcategory_id,
                "completed": completed,
                "missed": missed,
                "total": expected,
                "percentage": pct,
            }
        )

        total_completed_sum += completed
        total_missed_sum += missed
        total_expected_sum += expected
        capped_completed_sum += min(completed, expected)

    overall_percentage = (
        round(min(100.0, (capped_completed_sum / total_expected_sum) * 100), 1)
        if total_expected_sum > 0
        else 0.0
    )

    return {
        "period": period,
        "start_date": start_date,
        "end_date": end_date,
        "period_days": period_days,
        "total_completed": total_completed_sum,
        "total_missed": total_missed_sum,
        "total_expected": total_expected_sum,
        "overall_percentage": overall_percentage,
        "tasks": task_stats,
    }
