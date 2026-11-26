from django.contrib.auth.password_validation import validate_password
from rest_framework import serializers
from .models import User


class UserSerializer(serializers.ModelSerializer):
    role_display = serializers.CharField(source="get_role_display", read_only=True)
    password = serializers.CharField(write_only=True, required=False, allow_blank=False)

    class Meta:
        model = User
        fields = [
            "id",
            "username",
            "first_name",
            "last_name",
            "email",
            "phone",
            "role",
            "role_display",
            "assigned_location",
            "assigned_modules",
            "email_verified",
            "is_active",
            "password",
        ]
        read_only_fields = ["id"]

    def validate_email(self, value):
        email = (value or "").strip().lower()
        if email:
            qs = User.objects.filter(email__iexact=email)
            if self.instance is not None:
                qs = qs.exclude(pk=self.instance.pk)
            if qs.exists():
                raise serializers.ValidationError("Another user already has this email address.")
        return email

    def validate_assigned_modules(self, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise serializers.ValidationError("assigned_modules must be a list of module keys.")
        invalid = [m for m in value if m not in User.MODULE_KEYS]
        if invalid:
            raise serializers.ValidationError(f"Invalid module keys: {', '.join(invalid)}")
        return value

    def validate_role(self, value):
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        if actor and not actor.is_owner and value == User.Role.OWNER:
            raise serializers.ValidationError("Only an Owner can assign the Owner role.")
        return value

    def validate(self, attrs):
        request = self.context.get("request")
        actor = getattr(request, "user", None)
        if self.instance is not None and actor is not None:
            if self.instance.pk == actor.pk:
                if "role" in attrs and attrs["role"] != self.instance.role:
                    raise serializers.ValidationError({"role": "You cannot modify your own role."})
                if "assigned_modules" in attrs and attrs["assigned_modules"] != self.instance.assigned_modules:
                    raise serializers.ValidationError(
                        {"assigned_modules": "You cannot modify your own module permissions."}
                    )
                if "is_active" in attrs and attrs["is_active"] != self.instance.is_active:
                    raise serializers.ValidationError({"is_active": "You cannot deactivate your own account."})
            if not actor.is_owner and self.instance.is_owner:
                raise serializers.ValidationError("Only an Owner can modify Owner users.")
        return super().validate(attrs)

    def validate_password(self, value):
        validate_password(value)
        return value

    def create(self, validated_data):
        password = validated_data.pop("password", None)
        user = User(**validated_data)
        if password:
            user.set_password(password)
        else:
            user.set_unusable_password()
        user.save()
        return user

    def update(self, instance, validated_data):
        password = validated_data.pop("password", None)
        for attr, val in validated_data.items():
            setattr(instance, attr, val)
        if password:
            instance.set_password(password)
        instance.save()
        return instance
