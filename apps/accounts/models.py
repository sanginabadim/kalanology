"""Custom user model — identified by phone number."""

from django.contrib.auth.base_user import BaseUserManager
from django.contrib.auth.models import AbstractUser
from django.db import models


class UserManager(BaseUserManager):
    """Manager for the phone-based custom user model.

    Django's default UserManager hard-codes the ``username`` argument, so it
    cannot create users for a model without a ``username`` field. This manager
    follows the official Django docs pattern for custom user models.
    """

    use_in_migrations = True

    def _create_user(self, phone, password, **extra_fields):
        if not phone:
            raise ValueError("Phone number must be set")
        user = self.model(phone=phone, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_user(self, phone, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(phone, password, **extra_fields)

    def create_superuser(self, phone, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(phone, password, **extra_fields)


class User(AbstractUser):
    """User identified by phone number instead of a username.

    Phase 0 keeps the model minimal on purpose:
      - phone:     unique identifier / login credential
      - is_seller: flag reserved for future seller features
      - created_at / updated_at: standard timestamps

    Authentication (OTP), addresses, carts, orders and supplier
    relations are intentionally NOT part of this phase.
    """

    phone = models.CharField(max_length=15, unique=True, verbose_name="شماره موبایل")
    is_seller = models.BooleanField(default=False, verbose_name="فروشنده است")

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="به‌روزرسانی شده")

    username = None
    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = []

    objects = UserManager()

    class Meta:
        verbose_name = "کاربر"
        verbose_name_plural = "کاربران"

    def __str__(self):
        return self.phone


class OTPVerification(models.Model):
    """A single phone/OTP authentication record.

    Only the *hash* of the code is stored (``code_hash``) so the number is
    useless even if the database is exposed. All security limits (expiry,
    attempts, one-time use) are enforced by ``services.otp.verify_otp``.
    """

    phone = models.CharField(max_length=15, db_index=True, verbose_name="شماره موبایل")
    code_hash = models.CharField(max_length=128, verbose_name="کد (hash شده)")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="ایجاد شده")
    expires_at = models.DateTimeField(verbose_name="تاریخ انقضا")
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="تعداد تلاش")
    is_used = models.BooleanField(default=False, verbose_name="استفاده شده")
    ip_address = models.GenericIPAddressField(
        null=True, blank=True, verbose_name="نشانی IP"
    )
    user_agent = models.CharField(
        max_length=255, blank=True, default="", verbose_name="مرورگر"
    )

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "کد تأیید"
        verbose_name_plural = "کدهای تأیید"

    def __str__(self):
        return f"{self.phone} — {self.created_at:%H:%M}"