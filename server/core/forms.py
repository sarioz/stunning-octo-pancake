from datetime import date, timedelta
from decimal import Decimal

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .models import SOLID_DEFAULT_EXPIRY_DAYS, Bid, Solid, User


class SignupForm(forms.Form):
    name = forms.CharField(max_length=120)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    date_of_birth = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="You must be 18 or older. We keep only your birth year.",
    )
    home_label = forms.CharField(
        max_length=200,
        required=False,
        label="Home area",
        help_text="Optional, e.g. “The Greater New York Area.” Shown to all signed-in members.",
    )
    linkedin_url = forms.URLField(
        required=False,
        label="LinkedIn URL",
        help_text="Optional. Shown to all signed-in members.",
    )
    agree_18 = forms.BooleanField(required=True, label="I confirm I am 18 or older.")
    agree_no_money = forms.BooleanField(
        required=True, label="I understand no money changes hands on Solid."
    )

    def clean_email(self):
        email = self.cleaned_data["email"].lower()
        if User.objects.filter(email__iexact=email).exists():
            raise forms.ValidationError("An account with this email already exists.")
        return email

    def clean_date_of_birth(self):
        dob = self.cleaned_data["date_of_birth"]
        today = date.today()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if age < 18:
            raise forms.ValidationError("You must be at least 18 to use Solid.")
        return dob

    def clean_password(self):
        pw = self.cleaned_data["password"]
        validate_password(pw)
        return pw

    def save(self):
        data = self.cleaned_data
        # DOB is validated above, then minimized: keep only birth_year + adult_verified_at.
        return User.objects.create_user(
            email=data["email"],
            password=data["password"],
            name=data["name"],
            birth_year=data["date_of_birth"].year,
            adult_verified_at=timezone.now(),
            no_money_agreed_at=timezone.now(),
            home_label=data.get("home_label") or None,
            linkedin_url=data.get("linkedin_url") or None,
        )


class EditProfileForm(forms.ModelForm):
    class Meta:
        model = User
        fields = ["name", "home_label", "linkedin_url"]
        labels = {
            "name": "Display name",
            "home_label": "Home area",
            "linkedin_url": "LinkedIn URL",
        }
        help_texts = {
            "home_label": "A region like “The Greater New York Area.” Shown on your public profile.",
            "linkedin_url": "Optional. Shown on your public profile.",
        }

    def save(self, commit=True):
        user = super().save(commit=False)
        # Store blanks as NULL so the profile cleanly omits empty optional fields.
        user.home_label = user.home_label or None
        user.linkedin_url = user.linkedin_url or None
        if commit:
            user.save()
        return user


EXPIRY_PRESET_DAYS = [7, 14, SOLID_DEFAULT_EXPIRY_DAYS, 60, 90]


def _expiry_label(days):
    if days == 7:
        return "1 week"
    if days == 14:
        return "2 weeks"
    return f"{days} days"


def _expiry_choices():
    return [(str(d), _expiry_label(d)) for d in sorted(set(EXPIRY_PRESET_DAYS))]


class SolidForm(forms.ModelForm):
    expires_in_days = forms.TypedChoiceField(
        choices=_expiry_choices(),
        coerce=int,
        initial=str(SOLID_DEFAULT_EXPIRY_DAYS),
        label="Expires",
        help_text="Open asks auto-close after this so the feed stays fresh. You can extend it as the date nears.",
    )

    class Meta:
        model = Solid
        fields = ["description", "size_hours", "location_mode", "location_label"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
        }

    def save(self, commit=True):
        solid = super().save(commit=False)
        solid.expires_at = timezone.now() + timedelta(days=self.cleaned_data["expires_in_days"])
        if commit:
            solid.save()
        return solid


class BidForm(forms.ModelForm):
    class Meta:
        model = Bid
        fields = ["note"]
        widgets = {
            "note": forms.Textarea(
                attrs={"rows": 2, "placeholder": "Add a note (optional) — why you, or a question."}
            ),
        }
        labels = {"note": "Note"}


class ResolveForm(forms.Form):
    actual_hours = forms.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=Decimal("0.01"),
        label="Actual hours",
        help_text="Time actually spent. Recorded before resolving — this can't be undone.",
    )
