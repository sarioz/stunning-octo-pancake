from datetime import date

from django import forms
from django.contrib.auth.password_validation import validate_password
from django.utils import timezone

from .models import Solid, User


class SignupForm(forms.Form):
    name = forms.CharField(max_length=120)
    email = forms.EmailField()
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    date_of_birth = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="You must be 18 or older. We keep only your birth year.",
    )
    linkedin_url = forms.URLField(required=False)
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
            linkedin_url=data.get("linkedin_url") or None,
        )


class SolidForm(forms.ModelForm):
    class Meta:
        model = Solid
        fields = ["description", "size_hours", "location_mode", "location_label", "expires_at"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "expires_at": forms.DateTimeInput(attrs={"type": "datetime-local"}),
        }
