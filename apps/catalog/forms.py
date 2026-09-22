"""Catalog forms — the review form is the only user-facing writable surface."""

from django import forms

from .models import MAX_REVIEW_BODY_LENGTH, MIN_REVIEW_BODY_LENGTH, ProductReview


class ReviewForm(forms.ModelForm):
    """Create form for :class:`ProductReview`.

    Only ``body`` is client-editable; ``user``, ``product`` and
    ``is_verified_purchase`` are always set server-side in the create view, so
    no client value can ever reach them (mass-assignment is structurally
    impossible).
    """

    class Meta:
        model = ProductReview
        fields = ["body"]
        # A whitespace-only body is stripped by CharField and then hits the
        # required error — so the Persian message must live here, not only in
        # ``clean_body``.
        error_messages = {
            "body": {"required": "متن نظر نمی‌تواند خالی باشد."},
        }
        widgets = {
            "body": forms.Textarea(
                attrs={
                    "class": "form-control",
                    "rows": 4,
                    "maxlength": MAX_REVIEW_BODY_LENGTH,
                    "required": True,
                    "id": "review-body",
                }
            ),
        }

    def clean_body(self):
        body = (self.cleaned_data.get("body") or "").strip()
        if not body:
            raise forms.ValidationError("متن نظر نمی‌تواند خالی باشد.")
        if len(body) < MIN_REVIEW_BODY_LENGTH:
            raise forms.ValidationError(
                f"متن نظر باید حداقل {MIN_REVIEW_BODY_LENGTH} کاراکتر باشد."
            )
        if len(body) > MAX_REVIEW_BODY_LENGTH:
            raise forms.ValidationError(
                f"متن نظر حداکثر می‌تواند {MAX_REVIEW_BODY_LENGTH} کاراکتر باشد."
            )
        # Store the trimmed text — the database CHECK counts the stored length.
        return body