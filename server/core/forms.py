import re
from datetime import date, timedelta

from django import forms
from django.contrib.auth.forms import AuthenticationForm, SetPasswordForm
from django.contrib.auth.password_validation import (
    password_validators_help_texts,
    validate_password,
)
from django.contrib.gis.geos import Point
from django.utils import timezone

from .models import (
    SOLID_DEFAULT_EXPIRY_DAYS,
    USERNAME_MAX_LENGTH,
    USERNAME_MIN_LENGTH,
    USERNAME_PATTERN,
    Bid,
    LocationMode,
    PlaceGranularity,
    Report,
    ReportReason,
    Solid,
    User,
)


# A picked area must be finer than a US state (mirrors the geocoder's own filter).
SELECTABLE_GRANULARITIES = (PlaceGranularity.NEIGHBORHOOD, PlaceGranularity.LOCALITY)


def clean_place_pick(cleaned, prefix):
    """Validate an all-or-nothing pick under ``<prefix>_*`` and return its Point
    (or None when nothing was picked). Raises on a partial or too-broad pick."""
    lat, lon = cleaned.get(f"{prefix}_lat"), cleaned.get(f"{prefix}_lon")
    if (lat is None) != (lon is None):
        raise forms.ValidationError("Pick a place from the suggestions.")
    if lat is None:
        return None
    if cleaned.get(f"{prefix}_granularity") not in SELECTABLE_GRANULARITIES:
        raise forms.ValidationError("That area is too broad — choose a more specific place.")
    if not cleaned.get(f"{prefix}_label"):
        raise forms.ValidationError("Pick a place from the suggestions.")
    return Point(lon, lat, srid=4326)  # PostGIS is (lon, lat)


class HomePickerMixin(forms.Form):
    """The place picker submits a structured pick as hidden fields; this validates
    it and applies it to a User's home_* columns. A home may be an exact address or
    just a neighborhood; either way the precise point stays private (used only for
    distance) and only the coarse `home_label` is public."""

    home_lat = forms.FloatField(required=False, widget=forms.HiddenInput)
    home_lon = forms.FloatField(required=False, widget=forms.HiddenInput)
    home_granularity = forms.CharField(required=False, widget=forms.HiddenInput)
    home_display_name = forms.CharField(required=False, widget=forms.HiddenInput)
    home_label = forms.CharField(required=False, widget=forms.HiddenInput)
    home_query = forms.CharField(required=False)  # the visible box text (rendered by the partial)

    def clean(self):
        cleaned = super().clean()
        self._home_point = clean_place_pick(cleaned, "home")
        # Typed something but never selected a suggestion: don't silently drop it.
        if self._home_point is None and (cleaned.get("home_query") or "").strip():
            raise forms.ValidationError(
                "Pick your home from the suggestions, or clear the box to remove it."
            )
        return cleaned

    def apply_home(self, user):
        if self._home_point is not None:
            user.home_point = self._home_point
            # The full pick (address or area) is private — only home_label is public.
            user.home_place_name = self.cleaned_data.get("home_display_name") or None
            user.home_granularity = self.cleaned_data.get("home_granularity") or None
            user.home_label = self.cleaned_data.get("home_label") or None
        else:
            user.home_point = None
            user.home_place_name = None
            user.home_granularity = None
            user.home_label = None


class SignupForm(HomePickerMixin, forms.Form):
    name = forms.CharField(
        max_length=120,
        label="Your name",
        help_text=(
            "Please use your real name — it's how the people you help, and who help you, "
            "will know you. You won't be able to change it later."
        ),
        widget=forms.TextInput(attrs={"autocomplete": "name"}),
    )
    username = forms.CharField(
        max_length=USERNAME_MAX_LENGTH,
        help_text=(
            f"Lowercase letters and numbers, {USERNAME_MIN_LENGTH}–{USERNAME_MAX_LENGTH} "
            "characters. It's how you sign in — private, never shown to others — and it "
            "can't be changed later."
        ),
        widget=forms.TextInput(
            attrs={
                "autocomplete": "username",
                # Stop phones from capitalizing the first letter into an invalid username.
                "autocapitalize": "none",
                "spellcheck": "false",
            }
        ),
    )
    password = forms.CharField(
        # No field-level min_length: the length rule lives in AUTH_PASSWORD_VALIDATORS, and
        # the rules shown on the page are generated from those validators (password_rules).
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "data-reveal": ""}),
    )
    # Typed twice: password reset needs a verified email, which is optional and added later,
    # so a typo at signup could otherwise lock the account for good.
    password2 = forms.CharField(
        label="Confirm password",
        widget=forms.PasswordInput(attrs={"autocomplete": "new-password", "data-reveal": ""}),
    )
    date_of_birth = forms.DateField(
        widget=forms.DateInput(attrs={"type": "date"}),
        help_text="You must be 18 or older. We keep only your birth year.",
    )
    # Both agreements are prerequisites of use. The template says so up front ("Required to
    # join"), and these messages say which one was missed (not a generic "field is required").
    agree_18 = forms.BooleanField(
        required=True,
        label="I confirm I am 18 or older.",
        label_suffix="",  # a sentence, not a field name: no trailing colon
        error_messages={"required": "You must confirm you're 18 or older to sign up."},
    )
    agree_no_money = forms.BooleanField(
        required=True,
        label="I understand no money changes hands on Solid.",
        label_suffix="",
        error_messages={
            "required": "You must agree that no money changes hands to sign up."
        },
    )

    def clean_username(self):
        # Validate exactly what was typed (no silent lowercasing): the rule is lowercase-only.
        username = self.cleaned_data["username"].strip()
        if len(username) < USERNAME_MIN_LENGTH:
            raise forms.ValidationError(
                f"Use at least {USERNAME_MIN_LENGTH} characters."
            )
        if not re.fullmatch(USERNAME_PATTERN, username):
            raise forms.ValidationError(
                "Use only lowercase letters (a–z) and numbers (0–9) — no spaces or symbols."
            )
        if User.objects.filter(username=username).exists():
            raise forms.ValidationError("That username is taken.")
        return username

    def clean_date_of_birth(self):
        dob = self.cleaned_data["date_of_birth"]
        today = date.today()
        age = today.year - dob.year - ((today.month, today.day) < (dob.month, dob.day))
        if age < 18:
            raise forms.ValidationError("You must be at least 18 to use Solid.")
        return dob

    def clean(self):
        cleaned = super().clean()  # HomePickerMixin validates the home pick
        pw, pw2 = cleaned.get("password"), cleaned.get("password2")
        if pw and pw2 and pw != pw2:
            self.add_error("password2", "The passwords don't match.")
        return cleaned

    @property
    def password_rules(self):
        """The password policy, shown up front — generated from the configured validators so
        the displayed rules can't drift from the enforced ones."""
        return password_validators_help_texts()

    def clean_password(self):
        pw = self.cleaned_data["password"]
        # Validate against an unsaved user carrying the fields entered above (they're cleaned
        # first — field order), so the "too similar to your personal information" rule can
        # actually compare against the name and username.
        candidate = User(
            username=self.cleaned_data.get("username") or "",
            name=self.cleaned_data.get("name") or "",
        )
        validate_password(pw, user=candidate)
        return pw

    def save(self):
        data = self.cleaned_data
        # DOB is validated above, then minimized: keep only birth_year + adult_verified_at.
        user = User.objects.create_user(
            username=data["username"],
            password=data["password"],
            name=data["name"],
            birth_year=data["date_of_birth"].year,
            adult_verified_at=timezone.now(),
            no_money_agreed_at=timezone.now(),
        )
        self.apply_home(user)  # optional home pick → home_point + coarse home_label
        user.save()
        return user


class EditProfileForm(HomePickerMixin, forms.ModelForm):
    # Only the home location is self-editable. The display name is deliberately absent: it's
    # set once at signup and changeable only by an admin (Django admin), since it's most of how
    # members recognize each other.
    class Meta:
        model = User
        fields = []

    def save(self, commit=True):
        user = super().save(commit=False)
        self.apply_home(user)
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


class LoginForm(AuthenticationForm):
    """Adds a remember-me checkbox to Django's auth form; the login view maps it to
    the persistent vs. browser-session idle window (see core.session_policy)."""

    remember_me = forms.BooleanField(required=False, label="Keep me signed in on this device")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].widget.attrs.update({"autocapitalize": "none", "spellcheck": "false"})


class DeactivateAccountForm(forms.Form):
    """Step-up confirmation for the terminal deactivate action: re-enter the password
    and explicitly acknowledge. The view runs the withdraw cascade + soft-delete."""

    password = forms.CharField(
        widget=forms.PasswordInput,
        label="Confirm your password",
    )
    understand = forms.BooleanField(
        required=True,
        label="I understand this closes my open asks and bids and can't be undone.",
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("That password is incorrect.")
        return password


class ReportForm(forms.ModelForm):
    """Reason + optional details for a safety report. The subject (`reported_user`) and
    any context artifact are set by the view from the reported object, never the client."""

    class Meta:
        model = Report
        fields = ["reason", "details"]
        widgets = {
            "reason": forms.RadioSelect,
            "details": forms.Textarea(
                attrs={"rows": 3, "placeholder": "Add any context that helps us review this (optional)."}
            ),
        }
        labels = {"reason": "Why are you reporting this?", "details": "Details (optional)"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Drop Django's auto "---------" blank option from the radio — a report always
        # has a concrete reason and there's no meaningful empty state to pre-select.
        self.fields["reason"].choices = ReportReason.choices


class SolidForm(forms.ModelForm):
    expires_in_days = forms.TypedChoiceField(
        choices=_expiry_choices(),
        coerce=int,
        initial=str(SOLID_DEFAULT_EXPIRY_DAYS),
        label="Expires",
        help_text="Open asks auto-close after this so the feed stays fresh. You can extend it as the date nears.",
    )
    # Start location comes from the place picker (only when the solid isn't remote).
    location_lat = forms.FloatField(required=False, widget=forms.HiddenInput)
    location_lon = forms.FloatField(required=False, widget=forms.HiddenInput)
    location_granularity = forms.CharField(required=False, widget=forms.HiddenInput)
    location_place_name = forms.CharField(required=False, widget=forms.HiddenInput)
    location_display_name = forms.CharField(required=False, widget=forms.HiddenInput)
    location_label = forms.CharField(required=False, widget=forms.HiddenInput)

    class Meta:
        model = Solid
        fields = ["description", "size_hours", "location_mode"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "size_hours": forms.NumberInput(attrs={"min": 1, "step": 1, "inputmode": "numeric"}),
        }
        labels = {"size_hours": "Size (hours, optional)"}
        help_texts = {"size_hours": "A rough estimate in whole hours. Leave blank if you're not sure."}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        # Default the *form* to in-person: a mis-set remote favor is silent, whereas a
        # mis-set in-person one self-corrects (the required-location error prompts the
        # switch to Remote). The model default stays remote for programmatic creation.
        self.fields["location_mode"].initial = LocationMode.REQUIRED

    def clean(self):
        cleaned = super().clean()
        self._location_point = clean_place_pick(cleaned, "location")
        # An in-person solid needs a start point; a remote one ignores any pick.
        if cleaned.get("location_mode") != LocationMode.REMOTE and self._location_point is None:
            raise forms.ValidationError(
                "Add a start location, or switch to Remote if this favor isn't in person."
            )
        return cleaned

    def save(self, commit=True):
        solid = super().save(commit=False)
        solid.expires_at = timezone.now() + timedelta(days=self.cleaned_data["expires_in_days"])
        if self.cleaned_data.get("location_mode") != LocationMode.REMOTE and self._location_point:
            solid.location_point = self._location_point
            solid.location_label = self.cleaned_data.get("location_label") or None
            solid.location_granularity = self.cleaned_data.get("location_granularity") or None
            # The full precise address stays private to the asker, who shares it with the chosen
            # helper in the conversation when ready (see core.views.share_location).
            solid.location_precise_note = self.cleaned_data.get("location_display_name") or None
        else:
            solid.location_point = None
            solid.location_label = None
            solid.location_granularity = None
            solid.location_precise_note = None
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
    actual_hours = forms.IntegerField(
        min_value=1,
        label="Actual hours",
        help_text="Time actually spent, in whole hours. Recorded before resolving — this can't be undone.",
    )


class AddEmailForm(forms.Form):
    """Add or change the account's email. Step-up: the current password is required, so a
    hijacked session alone can't add an address and then reset the password."""

    email = forms.EmailField(
        label="Email address",
        widget=forms.EmailInput(attrs={"autocomplete": "email"}),
    )
    password = forms.CharField(
        label="Your current password",
        widget=forms.PasswordInput(attrs={"autocomplete": "current-password", "data-reveal": ""}),
    )

    def __init__(self, user, *args, **kwargs):
        self.user = user
        super().__init__(*args, **kwargs)

    def clean_email(self):
        email = self.cleaned_data["email"].strip().lower()
        if email == self.user.email:
            raise forms.ValidationError("That's already your email address.")
        return email

    def clean_password(self):
        password = self.cleaned_data["password"]
        if not self.user.check_password(password):
            raise forms.ValidationError("That password is incorrect.")
        return password


class PasswordResetRequestForm(forms.Form):
    identifier = forms.CharField(
        label="Your username or email address",
        max_length=254,
        widget=forms.TextInput(
            attrs={"autocomplete": "username", "autocapitalize": "none", "spellcheck": "false"}
        ),
    )

    def matching_user(self):
        """The active account this identifies that has a verified email, or None. Callers
        must not reveal which (no account enumeration)."""
        ident = self.cleaned_data["identifier"].strip().lower()
        field = "email" if "@" in ident else "username"
        return (
            User.objects.filter(**{field: ident}, is_active=True, email__isnull=False)
            .first()
        )


class ResetPasswordForm(SetPasswordForm):
    """Django's set-password form (validators, typed twice) with the show/hide toggle and the
    password rules shown up front, as at signup."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for name in ("new_password1", "new_password2"):
            self.fields[name].widget.attrs.update({"autocomplete": "new-password", "data-reveal": ""})
            self.fields[name].help_text = ""

    @property
    def password_rules(self):
        return password_validators_help_texts()
