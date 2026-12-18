
import factory
from django.contrib.auth import get_user_model


class UserFactory:

    @classmethod
    def create(cls, **overrides):
        User = get_user_model()

        data = {
            "email": f"user{User.objects.count() + 1}@example.com",
            "first_name": "Test",
            "last_name": "User",
            "password": "TestPassword123!",
        }

        data.update(overrides)

        password = data.pop("password")

        return User.objects.create_user(
            password=password,
            **data,
        )
