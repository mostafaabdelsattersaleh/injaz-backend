from typing import List, Optional
from fastapi import FastAPI, Depends, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import or_

import models
import schemas
from database import engine, get_db
from auth import hash_password, verify_password, create_access_token, get_current_user

# إنشاء الجداول تلقائياً في قاعدة بيانات هوستنجر عند التشغيل
models.Base.metadata.create_all(bind=engine)

app = FastAPI(title="Injaz Task Manager API")

# السماح للواجهة الأمامية بالاتصال بالباك إند
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # يمكنك حصره لاحقاً على https://cs55ai.com
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

DEFAULT_SUBCATEGORIES = [
    {"name": "جانب ديني", "category": "daily", "color": "#10b981"},
    {"name": "عمل ودراسة", "category": "daily", "color": "#6366f1"},
    {"name": "صحة ورياضة", "category": "daily", "color": "#f59e0b"},
    {"name": "تطوير مهارات", "category": "weekly", "color": "#3b82f6"},
    {"name": "أهداف الأسبوع", "category": "weekly", "color": "#8b5cf6"},
    {"name": "تخطيط ومراجعة", "category": "monthly", "color": "#ec4899"},
]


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

    # إضافة التصنيفات الفرعية الافتراضية للحساب الجديد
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


# ================== التصنيفات الفرعية (Subcategories) ==================
@app.get("/api/subcategories", response_model=List[schemas.SubcategoryOut])
def list_subcategories(
    category: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    query = db.query(models.Subcategory).filter(models.Subcategory.user_id == current_user.id)
    if category:
        query = query.filter(models.Subcategory.category == category)
    return query.order_by(models.Subcategory.id.asc()).all()


@app.post("/api/subcategories", response_model=schemas.SubcategoryOut, status_code=status.HTTP_201_CREATED)
def create_subcategory(
    payload: schemas.SubcategoryCreate,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    sub = models.Subcategory(
        user_id=current_user.id,
        name=payload.name.strip(),
        category=payload.category,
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

    # فك ارتباط المهام بهذا التصنيف قبل حذفه حتى لا تُحذف المهام
    db.query(models.Task).filter(
        models.Task.subcategory_id == sub_id,
        models.Task.user_id == current_user.id,
    ).update({models.Task.subcategory_id: None})

    db.delete(sub)
    db.commit()
    return None


# ================== المهام (Tasks) ==================
@app.get("/api/tasks", response_model=List[schemas.TaskOut])
def list_tasks(
    category: Optional[str] = None,
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    query = db.query(models.Task).filter(models.Task.user_id == current_user.id)
    if category:
        query = query.filter(models.Task.category == category)
    return query.order_by(models.Task.created_at.desc()).all()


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

    task = models.Task(user_id=current_user.id, **payload.model_dump())
    db.add(task)
    db.commit()
    db.refresh(task)
    return task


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

    db.commit()
    db.refresh(task)
    return task


@app.patch("/api/tasks/{task_id}/toggle", response_model=schemas.TaskOut)
def toggle_task(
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

    task.is_completed = not task.is_completed
    db.commit()
    db.refresh(task)
    return task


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

    db.delete(task)
    db.commit()
    return None