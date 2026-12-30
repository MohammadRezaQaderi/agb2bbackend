from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Integer,
    Index,
    String,
    Text,
    Unicode,
    UnicodeText,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from helper.db.sqlalchemy.base import Base, TimestampMixin


class User(Base, TimestampMixin):
    __tablename__ = "users"

    user_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str] = mapped_column(Unicode(12), nullable=False)
    password: Mapped[str] = mapped_column(Unicode(255), nullable=False)
    role: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)

    institute: Mapped["Institute | None"] = relationship(back_populates="user")
    school: Mapped["School | None"] = relationship(back_populates="user")
    owner_consultant: Mapped["OwnerConsultant | None"] = relationship(back_populates="user")
    consultant_profile: Mapped["Consultant | None"] = relationship(
        back_populates="user",
        foreign_keys="Consultant.user_id",
    )
    student_profile: Mapped["Student | None"] = relationship(
        back_populates="user",
        foreign_keys="Student.user_id",
    )


class Institute(Base, TimestampMixin):
    __tablename__ = "ins"

    ins_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    name: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    logo: Mapped[str | None] = mapped_column(Text, nullable=True)
    verify: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(back_populates="institute")


class School(Base, TimestampMixin):
    __tablename__ = "sch"

    sch_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    name: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    logo: Mapped[str | None] = mapped_column(Text, nullable=True)
    verify: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(back_populates="school")


class OwnerConsultant(Base, TimestampMixin):
    __tablename__ = "ocon"

    ocon_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    first_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    last_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    logo: Mapped[str | None] = mapped_column(Text, nullable=True)
    sex: Mapped[int | None] = mapped_column(Integer, nullable=True)
    verify: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(back_populates="owner_consultant")


class Consultant(Base, TimestampMixin):
    __tablename__ = "con"

    con_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    first_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    last_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    sex: Mapped[int | None] = mapped_column(Integer, nullable=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    editor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(
        back_populates="consultant_profile",
        foreign_keys=[user_id],
    )
    owner: Mapped[User | None] = relationship(foreign_keys=[owner_user_id])


class Student(Base, TimestampMixin):
    __tablename__ = "stu"

    stu_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    first_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    last_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    sex: Mapped[int | None] = mapped_column(Integer, nullable=True)
    city: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    access: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    comment: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    birth_date: Mapped[str | None] = mapped_column(Unicode(4), nullable=True)
    education_level: Mapped[str | None] = mapped_column(Unicode(10), nullable=True)
    education_field: Mapped[str | None] = mapped_column(Unicode(30), nullable=True)
    is_archived: Mapped[bool] = mapped_column(
        Boolean,
        nullable=False,
        default=False,
        server_default="0",
    )
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    archived_by: Mapped[int | None] = mapped_column(Integer, nullable=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    consultant_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    adder_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    editor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)

    user: Mapped[User] = relationship(
        back_populates="student_profile",
        foreign_keys=[user_id],
    )
    owner: Mapped[User | None] = relationship(foreign_keys=[owner_user_id])
    consultant_user: Mapped[User | None] = relationship(foreign_keys=[consultant_user_id])


class Capacity(Base, TimestampMixin):
    __tablename__ = "capacity"

    capacity_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)

    packages: Mapped[list["CapacityPackage"]] = relationship(back_populates="capacity")


class CapacityPackage(Base, TimestampMixin):
    __tablename__ = "capacity_package"
    __table_args__ = (
        Index(
            "uq_capacity_package_user_package",
            "user_id",
            "package_name",
            unique=True,
            mssql_where=text("user_id IS NOT NULL AND package_name IS NOT NULL"),
            sqlite_where=text("user_id IS NOT NULL AND package_name IS NOT NULL"),
        ),
    )

    capacity_package_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    capacity_id: Mapped[int | None] = mapped_column(ForeignKey("capacity.capacity_id"), nullable=True)
    package_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    total_allowed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    allowed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    used: Mapped[int | None] = mapped_column(Integer, nullable=True)

    capacity: Mapped[Capacity | None] = relationship(back_populates="packages")


class CapacityLog(Base, TimestampMixin):
    __tablename__ = "capacity_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capacity_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capacity_package_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    package_name: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    allowed: Mapped[int | None] = mapped_column(Integer, nullable=True)
    used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    change: Mapped[int | None] = mapped_column("change", Integer, nullable=True)


class StudentPackageAccess(Base, TimestampMixin):
    __tablename__ = "student_package_access"
    __table_args__ = (UniqueConstraint("stu_user_id", "package_name", name="uq_student_package_access"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), nullable=False)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    consultant_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    package_name: Mapped[str] = mapped_column(Unicode(50), nullable=False)
    permission: Mapped[int] = mapped_column(Integer, nullable=False)
    limit: Mapped[int] = mapped_column("limit", Integer, nullable=False)


class Setting(Base, TimestampMixin):
    __tablename__ = "setting"
    __table_args__ = (
        UniqueConstraint("user_id", "package_name", "quiz_id", name="uq_setting_user_package_quiz"),
    )

    setting_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    package_name: Mapped[str] = mapped_column(String(25), nullable=False)
    description: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    voice: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    quiz_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    editor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Token(Base, TimestampMixin):
    __tablename__ = "tokens"

    token_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    token: Mapped[str | None] = mapped_column(Text, nullable=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)


class Payment(Base, TimestampMixin):
    __tablename__ = "payment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    phone: Mapped[str] = mapped_column(Unicode(12), nullable=False)
    state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    status: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    discount_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    track_id: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    discount_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    saleReferenceId: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    token: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    product_data: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class PaymentLog(Base, TimestampMixin):
    __tablename__ = "payment_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_id: Mapped[int] = mapped_column(Integer, nullable=False)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    phone: Mapped[str] = mapped_column(Unicode(12), nullable=False)
    state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    status: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    discount_price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    track_id: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    discount_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    saleReferenceId: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    message: Mapped[str | None] = mapped_column(Text, nullable=True)
    token: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    product_data: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class PurchaseOrder(Base, TimestampMixin):
    __tablename__ = "purchase_order"
    __table_args__ = (
        UniqueConstraint("purchaser_user_id", "idempotency_key", name="uq_purchase_order_purchaser_idempotency"),
        UniqueConstraint("order_id", "purchaser_user_id", name="uq_purchase_order_id_purchaser"),
        CheckConstraint("total_amount_toman >= 0", name="ck_purchase_order_total_nonnegative"),
        CheckConstraint("purchaser_role IN ('ins','sch','ocon')", name="ck_purchase_order_purchaser_role"),
        CheckConstraint("state IN ('draft','pending','paid','failed','canceled','expired')", name="ck_purchase_order_state"),
        CheckConstraint("currency = 'IRT'", name="ck_purchase_order_currency"),
        Index("ix_purchase_order_purchaser_created", "purchaser_user_id", "created_time"),
        Index("ix_purchase_order_state_expires", "state", "expires_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    purchaser_user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    purchaser_role: Mapped[str] = mapped_column(Unicode(20), nullable=False)
    purchaser_profile_id: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    request_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    total_amount_toman: Mapped[int] = mapped_column(Integer, nullable=False)
    price_schedule_version: Mapped[str] = mapped_column(String(100), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="draft")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    canceled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PurchaseOrderItem(Base, TimestampMixin):
    __tablename__ = "purchase_order_item"
    __table_args__ = (
        UniqueConstraint("order_id", "category", "product_id", name="uq_purchase_order_item_product"),
        UniqueConstraint("order_id", "id", name="uq_purchase_order_item_order_id"),
        CheckConstraint("quantity > 0", name="ck_purchase_order_item_quantity_positive"),
        CheckConstraint(
            "unit_price_toman >= 0 AND line_total_toman >= 0",
            name="ck_purchase_order_item_amounts_nonnegative",
        ),
        CheckConstraint(
            "line_total_toman = unit_price_toman * quantity",
            name="ck_purchase_order_item_total_matches_quantity",
        ),
        Index("ix_purchase_order_item_order", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("purchase_order.order_id"), nullable=False)
    category: Mapped[str] = mapped_column(String(10), nullable=False)
    product_id: Mapped[str] = mapped_column(String(50), nullable=False)
    product_name: Mapped[str] = mapped_column(Unicode(200), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_toman: Mapped[int] = mapped_column(Integer, nullable=False)
    line_total_toman: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    price_source: Mapped[str] = mapped_column(String(50), nullable=False)
    price_schedule_version: Mapped[str] = mapped_column(String(100), nullable=False)


class PaymentAttempt(Base, TimestampMixin):
    __tablename__ = "payment_attempt"
    __table_args__ = (
        UniqueConstraint("order_id", "attempt_number", name="uq_payment_attempt_order_number"),
        UniqueConstraint("order_id", "idempotency_key", name="uq_payment_attempt_order_idempotency"),
        UniqueConstraint("order_id", "id", name="uq_payment_attempt_order_id"),
        CheckConstraint("amount_toman >= 0", name="ck_payment_attempt_amount_nonnegative"),
        CheckConstraint("state IN ('created','initialized','verified','failed','canceled','expired')", name="ck_payment_attempt_state"),
        Index("ix_payment_attempt_order_state", "order_id", "state"),
        Index(
            "uq_payment_attempt_provider_payment",
            "provider",
            "provider_payment_id",
            unique=True,
            mssql_where=text("provider IS NOT NULL AND provider_payment_id IS NOT NULL"),
            sqlite_where=text("provider IS NOT NULL AND provider_payment_id IS NOT NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[str] = mapped_column(String(36), nullable=False, unique=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("purchase_order.order_id"), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(100), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(50), nullable=True)
    provider_payment_id: Mapped[str | None] = mapped_column(String(150), nullable=True)
    redirect_url_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount_toman: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    state: Mapped[str] = mapped_column(String(20), nullable=False, default="created")
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class PaymentVerification(Base, TimestampMixin):
    __tablename__ = "payment_verification"
    __table_args__ = (
        UniqueConstraint("provider", "provider_reference", name="uq_payment_verification_provider_reference"),
        UniqueConstraint("payment_attempt_id", name="uq_payment_verification_attempt"),
        UniqueConstraint("order_id", "id", name="uq_payment_verification_order_id"),
        ForeignKeyConstraint(
            ["order_id", "payment_attempt_id"],
            ["payment_attempt.order_id", "payment_attempt.id"],
            name="fk_payment_verification_attempt_order",
        ),
        CheckConstraint("amount_toman >= 0", name="ck_payment_verification_amount_nonnegative"),
        CheckConstraint("outcome IN ('succeeded','failed','canceled','expired')", name="ck_payment_verification_outcome"),
        Index("ix_payment_verification_order", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    payment_attempt_id: Mapped[int] = mapped_column(ForeignKey("payment_attempt.id"), nullable=False)
    order_id: Mapped[str] = mapped_column(ForeignKey("purchase_order.order_id"), nullable=False)
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    provider_reference: Mapped[str] = mapped_column(String(150), nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False)
    amount_toman: Mapped[int] = mapped_column(Integer, nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False)
    verification_payload_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verified_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)


class CapacityAllocation(Base, TimestampMixin):
    __tablename__ = "capacity_allocation"
    __table_args__ = (
        UniqueConstraint("order_item_id", name="uq_capacity_allocation_order_item"),
        UniqueConstraint("idempotency_key", name="uq_capacity_allocation_idempotency"),
        ForeignKeyConstraint(
            ["order_id", "order_item_id"],
            ["purchase_order_item.order_id", "purchase_order_item.id"],
            name="fk_capacity_allocation_item_order",
        ),
        ForeignKeyConstraint(
            ["order_id", "purchaser_user_id"],
            ["purchase_order.order_id", "purchase_order.purchaser_user_id"],
            name="fk_capacity_allocation_order_purchaser",
        ),
        ForeignKeyConstraint(
            ["order_id", "payment_verification_id"],
            ["payment_verification.order_id", "payment_verification.id"],
            name="fk_capacity_allocation_verification_order",
        ),
        CheckConstraint("quantity > 0", name="ck_capacity_allocation_quantity_positive"),
        Index("ix_capacity_allocation_order", "order_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("purchase_order.order_id"), nullable=False)
    order_item_id: Mapped[int] = mapped_column(ForeignKey("purchase_order_item.id"), nullable=False)
    purchaser_user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    capacity_package_id: Mapped[int] = mapped_column(ForeignKey("capacity_package.capacity_package_id"), nullable=False)
    product_id: Mapped[str] = mapped_column(String(50), nullable=False)
    quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(120), nullable=False)
    payment_verification_id: Mapped[int] = mapped_column(ForeignKey("payment_verification.id"), nullable=False)


class Discount(Base, TimestampMixin):
    __tablename__ = "discounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    discount_percentage: Mapped[float | None] = mapped_column(Float, nullable=True)
    used: Mapped[int | None] = mapped_column(Integer, nullable=True)
    count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    used_apply: Mapped[int | None] = mapped_column(Integer, nullable=True)
    count_apply: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expire_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class UsingDiscount(Base, TimestampMixin):
    __tablename__ = "using_discount"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    phone: Mapped[str] = mapped_column(Unicode(12), nullable=False)


class OtpLog(Base, TimestampMixin):
    __tablename__ = "otp_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str | None] = mapped_column(String(12), nullable=True)
    code: Mapped[str | None] = mapped_column(String(10), nullable=True)
    type_otp: Mapped[str | None] = mapped_column(String(10), nullable=True)
    provider_resp: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class Product(Base, TimestampMixin):
    __tablename__ = "product"

    product_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    price: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    image: Mapped[str | None] = mapped_column(Text, nullable=True)


class Comment(Base, TimestampMixin):
    __tablename__ = "comments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str | None] = mapped_column(Unicode(400), nullable=True)
    comment: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    rating: Mapped[float | None] = mapped_column(Float, nullable=True)
    persian_date: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    user_id: Mapped[int] = mapped_column(Integer, nullable=False)
    phone: Mapped[str] = mapped_column(Unicode(12), nullable=False)
    role: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    db_name: Mapped[str] = mapped_column(Unicode(400), nullable=False)


class ApiLog(Base, TimestampMixin):
    __tablename__ = "api_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    phone: Mapped[str | None] = mapped_column(Unicode(12), nullable=True)
    end_point: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    func_name: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    data: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    error_p: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class Admin(Base, TimestampMixin):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_name: Mapped[str] = mapped_column(Unicode(100), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="active")
    created_by: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)


class AdminLog(Base):
    __tablename__ = "admin_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)
    admin_name: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    action_type: Mapped[str] = mapped_column(String(100), nullable=False)
    target_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    target_phone: Mapped[str | None] = mapped_column(Unicode(12), nullable=True)
    request_data: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    response_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    response_message: Mapped[str | None] = mapped_column(Unicode(500), nullable=True)
    tracking_code: Mapped[str | None] = mapped_column(String(100), nullable=True)
    created_time: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, nullable=True)


class AdminSession(Base):
    """Short-lived admin panel session (NAMA-07). Only the SHA-256 of the session token is stored.

    Issued by ``/ag_api/admin_signin`` in exchange for an admin's personal token; expires, and is
    revoked on sign-out. Revoking or disabling the admin ends every session.
    """

    __tablename__ = "admin_session"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("admins.id"), nullable=False)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NamaPriceSchedule(Base):
    """An immutable NAMA price configuration (draft until activated through NamaPriceState)."""

    __tablename__ = "nama_price_schedule"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_by_admin_id: Mapped[int] = mapped_column(ForeignKey("admins.id"), nullable=False)
    note: Mapped[str | None] = mapped_column(Unicode(200), nullable=True)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, nullable=False)


class NamaPriceTier(Base):
    __tablename__ = "nama_price_tier"
    __table_args__ = (
        UniqueConstraint("schedule_id", "position", name="uq_nama_price_tier_position"),
        UniqueConstraint("schedule_id", "min_quantity", name="uq_nama_price_tier_min"),
        CheckConstraint("min_quantity >= 1", name="ck_nama_price_tier_min"),
        CheckConstraint("unit_price_toman > 0", name="ck_nama_price_tier_price"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey("nama_price_schedule.id"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    min_quantity: Mapped[int] = mapped_column(Integer, nullable=False)
    unit_price_toman: Mapped[int] = mapped_column(BigInteger, nullable=False)


class NamaPriceState(Base):
    """Singleton (id = 1): the active schedule (NULL = unconfigured, checkout closed) and a
    revision that every activation must name, so conflicting updates cannot both apply."""

    __tablename__ = "nama_price_state"
    __table_args__ = (CheckConstraint("id = 1", name="ck_nama_price_state_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    active_schedule_id: Mapped[int | None] = mapped_column(ForeignKey("nama_price_schedule.id"), nullable=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    updated_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    updated_by_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id"), nullable=True)


class NamaPriceActivation(Base):
    """Audit trail of pricing publications (previous and new schedule, who, when)."""

    __tablename__ = "nama_price_activation"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_key: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    revision: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    previous_schedule_id: Mapped[int | None] = mapped_column(ForeignKey("nama_price_schedule.id"), nullable=True)
    new_schedule_id: Mapped[int | None] = mapped_column(ForeignKey("nama_price_schedule.id"), nullable=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("admins.id"), nullable=False)
    created_time: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, nullable=False)


class Notification(Base, TimestampMixin):
    __tablename__ = "notifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    roles: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    title: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    description: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    added_by: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    priority: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    persian_date: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)
    full_text: Mapped[str | None] = mapped_column("fullText", UnicodeText, nullable=True)


class NotificationRead(Base):
    __tablename__ = "notification_reads"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    created_time: Mapped[datetime | None] = mapped_column(DateTime, default=datetime.now, nullable=True)


class QuizAttempt(Base, TimestampMixin):
    __tablename__ = "quiz_attempt"
    __table_args__ = (
        UniqueConstraint("user_id", "quiz_kind", "quiz_id", name="uq_quiz_attempt_user_kind_quiz"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    quiz_kind: Mapped[str] = mapped_column(String(25), nullable=False)
    quiz_id: Mapped[int] = mapped_column(Integer, nullable=False)
    definition_version: Mapped[str] = mapped_column(String(50), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(50), nullable=False)
    state: Mapped[int] = mapped_column(Integer, nullable=False)
    remain_time: Mapped[int | None] = mapped_column(Integer, nullable=True)
    owner_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    consultant_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)


class QuizQuestionAnswer(Base, TimestampMixin):
    __tablename__ = "quiz_question_answer"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("quiz_attempt.id"), nullable=False)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    quiz_kind: Mapped[str] = mapped_column(String(25), nullable=False)
    quiz_id: Mapped[int] = mapped_column(Integer, nullable=False)
    question_id: Mapped[int] = mapped_column(Integer, nullable=False)
    answer_value: Mapped[str] = mapped_column(UnicodeText, nullable=False)


class QuizLabel(Base, TimestampMixin):
    __tablename__ = "quiz_labels"
    __table_args__ = (
        UniqueConstraint("user_id", "quiz_kind", name="uq_quiz_labels_user_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    quiz_kind: Mapped[str] = mapped_column(String(50), nullable=False)
    labels_json: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    metadata_json: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    definition_version: Mapped[str] = mapped_column(String(50), nullable=False)
    scoring_version: Mapped[str] = mapped_column(String(50), nullable=False)


class QuizMissingAnswer(Base, TimestampMixin):
    __tablename__ = "quiz_missing_answers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    question_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class RedisLog(Base, TimestampMixin):
    __tablename__ = "redis_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    kind: Mapped[str | None] = mapped_column(Unicode(50), nullable=True)  # widened by the NAMA migration
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    phone: Mapped[str | None] = mapped_column(Unicode(12), nullable=True)


class Score(Base, TimestampMixin):
    __tablename__ = "scores"

    scores_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    quiz_score: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    brain_fields: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    brain_categories: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    brain_branches: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class SclScore(Base, TimestampMixin):
    __tablename__ = "scl_scores"

    scores_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    scl_date: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class ResultState(Base, TimestampMixin):
    __tablename__ = "result_state"

    result_state_id: Mapped[int | None] = mapped_column(Integer, Identity(), nullable=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    t_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    r_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    e_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    a_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    m_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    f_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)
    i_state: Mapped[str | None] = mapped_column(Unicode(100), nullable=True)


class HedayatField(Base, TimestampMixin):
    __tablename__ = "hedayat_fields"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.user_id"), nullable=True)
    suggested: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)
    other: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


# --- NAMA (unified product). Additive tables only; existing tables are not altered so the
# current application keeps working until the coordinated cutover. See docs/nama/.

NAMA_PACKAGE = "NAMA"


class NamaAccountPolicy(Base, TimestampMixin):
    """The single current access policy of an ins/sch/ocon account (admin-managed)."""

    __tablename__ = "nama_account_policy"

    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), primary_key=True)
    ag_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    scl_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    psy_default_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Explicit per-package exceptions, e.g. {"PSY_ANX": false}. Unlisted packages use the default.
    psy_rules_json: Mapped[str] = mapped_column(UnicodeText, nullable=False, default="{}")
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)


class NamaRequest(Base, TimestampMixin):
    """Idempotency and audit record of every NAMA balance-changing request."""

    __tablename__ = "nama_request"
    __table_args__ = (
        UniqueConstraint("actor_kind", "actor_id", "request_key", name="uq_nama_request_actor_key"),
        CheckConstraint("actor_kind IN ('admin', 'user', 'system')", name="ck_nama_request_actor_kind"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_kind: Mapped[str] = mapped_column(String(10), nullable=False)
    actor_id: Mapped[int] = mapped_column(Integer, nullable=False)
    request_key: Mapped[str] = mapped_column(String(100), nullable=False)
    action: Mapped[str] = mapped_column(String(40), nullable=False)
    target: Mapped[str] = mapped_column(String(100), nullable=False)
    owner_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    stu_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    capacity_log_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    result_json: Mapped[str | None] = mapped_column(UnicodeText, nullable=True)


class NamaAssignment(Base, TimestampMixin):
    """At most one per student (database-enforced); holds the immutable policy snapshot."""

    __tablename__ = "nama_assignment"
    __table_args__ = (
        UniqueConstraint("stu_user_id", name="uq_nama_assignment_student"),
        CheckConstraint(
            "source IN ('ordinary', 'legacy_migrated')", name="ck_nama_assignment_source"
        ),
        CheckConstraint("future_psy_attempts >= 0", name="ck_nama_assignment_future"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), nullable=False)
    owner_user_id: Mapped[int] = mapped_column(ForeignKey("users.user_id"), nullable=False)
    source: Mapped[str] = mapped_column(String(20), nullable=False)
    request_id: Mapped[int | None] = mapped_column(ForeignKey("nama_request.id"), nullable=True)
    snapshot_json: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    future_psy_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_by: Mapped[int | None] = mapped_column(Integer, nullable=True)


class NamaEntitlement(Base, TimestampMixin):
    """Package quota of an assigned student. Start/report flags stay in student_package_access."""

    __tablename__ = "nama_entitlement"
    __table_args__ = (
        UniqueConstraint("stu_user_id", "package_name", name="uq_nama_entitlement_student_package"),
        CheckConstraint(
            "attempts_allowed >= 0 AND attempts_used >= 0 AND attempts_used <= attempts_allowed",
            name="ck_nama_entitlement_attempts",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    assignment_id: Mapped[int] = mapped_column(ForeignKey("nama_assignment.id"), nullable=False)
    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), nullable=False)
    package_name: Mapped[str] = mapped_column(Unicode(50), nullable=False)
    attempts_allowed: Mapped[int] = mapped_column(Integer, nullable=False)
    attempts_used: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    origin: Mapped[str] = mapped_column(String(20), nullable=False, default="allocation")
    # Number of the completed attempt after which the counselor enabled the next one. It stops
    # matching as soon as that next attempt is completed, so every enabling is used once.
    restart_after_attempt: Mapped[int | None] = mapped_column(Integer, nullable=True)


class StudentGamesAccess(Base, TimestampMixin):
    """A counselor's games switch for one student. No row means the games are open (the default)."""

    __tablename__ = "student_games_access"

    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), primary_key=True, autoincrement=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    changed_by: Mapped[int] = mapped_column(Integer, nullable=False)



class NamaPackageAttempt(Base, TimestampMixin):
    """One pass through every questionnaire of a package; owns the attempt identity.

    ``storage_kind`` is the key used in the existing quiz/label tables (see
    helper/quiz/attempt_kind.py). Report generation state is separate from completion.
    """

    __tablename__ = "nama_package_attempt"
    __table_args__ = (
        UniqueConstraint("stu_user_id", "package_name", "attempt_no", name="uq_nama_package_attempt_no"),
        UniqueConstraint("stu_user_id", "storage_kind", name="uq_nama_package_attempt_storage"),
        Index(
            "uq_nama_package_attempt_open",
            "stu_user_id",
            "package_name",
            unique=True,
            mssql_where=text("state = 'in_progress'"),
            sqlite_where=text("state = 'in_progress'"),
        ),
        CheckConstraint("attempt_no >= 1", name="ck_nama_package_attempt_no"),
        CheckConstraint("state IN ('in_progress', 'completed')", name="ck_nama_package_attempt_state"),
        CheckConstraint(
            "report_status IN ('none', 'pending', 'queued', 'generating', 'ready', 'failed')",
            name="ck_nama_package_attempt_report",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), nullable=False)
    package_name: Mapped[str] = mapped_column(Unicode(50), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    storage_kind: Mapped[str] = mapped_column(String(25), nullable=False)
    entitlement_id: Mapped[int] = mapped_column(ForeignKey("nama_entitlement.id"), nullable=False)
    origin: Mapped[str] = mapped_column(String(20), nullable=False, default="nama")
    state: Mapped[str] = mapped_column(String(12), nullable=False, default="in_progress")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    report_status: Mapped[str] = mapped_column(String(12), nullable=False, default="none")
    report_requested_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    report_enqueued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    report_updated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)



class NamaAttemptQuality(Base, TimestampMixin):
    """Response-quality indicators of one completed package attempt (NAMA-10).

    One row per ``nama_package_attempt``; evaluated per questionnaire, stored per attempt.
    ``details_json`` holds per-questionnaire aggregates only, never answers.
    """

    __tablename__ = "nama_attempt_quality"
    __table_args__ = (
        UniqueConstraint("attempt_id", name="uq_nama_attempt_quality_attempt"),
        UniqueConstraint("stu_user_id", "package_name", "attempt_no", name="uq_nama_attempt_quality_identity"),
        CheckConstraint(
            "status IN ('confirmed_clear', 'flagged', 'not_evaluated')", name="ck_nama_attempt_quality_status"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    attempt_id: Mapped[int] = mapped_column(ForeignKey("nama_package_attempt.id"), nullable=False)
    stu_user_id: Mapped[int] = mapped_column(ForeignKey("stu.user_id"), nullable=False)
    package_name: Mapped[str] = mapped_column(Unicode(50), nullable=False)
    attempt_no: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    fast_responses: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    repeated_answers: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    rule_version: Mapped[str | None] = mapped_column(String(40), nullable=True)
    details_json: Mapped[str] = mapped_column(UnicodeText, nullable=False, default="{}")
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class NamaConversionRun(Base, TimestampMixin):
    """The one legacy AG/SCL -> NAMA conversion of this database (NAMA-04).

    ``state = 'verified'`` is the readiness marker NAMA requires before it can run.
    """

    __tablename__ = "nama_conversion_run"
    __table_args__ = (
        UniqueConstraint("singleton", name="uq_nama_conversion_run_singleton"),
        UniqueConstraint("run_key", name="uq_nama_conversion_run_key"),
        CheckConstraint("singleton = 1", name="ck_nama_conversion_run_singleton"),
        CheckConstraint("state IN ('applied', 'verified')", name="ck_nama_conversion_run_state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    singleton: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    run_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_database: Mapped[str] = mapped_column(Unicode(128), nullable=False)
    target_database: Mapped[str] = mapped_column(Unicode(128), nullable=False)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    summary_json: Mapped[str] = mapped_column(UnicodeText, nullable=False)
    applied_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    verified_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


__all__ = [
    "Admin",
    "AdminLog",
    "AdminSession",
    "NamaPriceActivation",
    "NamaPriceSchedule",
    "NamaPriceState",
    "NamaPriceTier",
    "ApiLog",
    "Capacity",
    "CapacityLog",
    "CapacityPackage",
    "Consultant",
    "Institute",
    "OwnerConsultant",
    "Comment",
    "Notification",
    "NotificationRead",
    "Payment",
    "PaymentLog",
    "Discount",
    "HedayatField",
    "UsingDiscount",
    "NamaAccountPolicy",
    "StudentGamesAccess",
    "NamaAssignment",
    "NamaEntitlement",
    "NamaPackageAttempt",
    "NamaConversionRun",
    "NamaRequest",
    "OtpLog",
    "Product",
    "QuizAttempt",
    "QuizQuestionAnswer",
    "QuizMissingAnswer",
    "RedisLog",
    "ResultState",
    "School",
    "SclScore",
    "Score",
    "Setting",
    "Student",
    "StudentPackageAccess",
    "Token",
    "User",
]
