from django.test import TestCase

from tests.factories.user_factory import UserFactory
from tests.factories.company_factory import CompanyFactory


class CompanyTestCase(TestCase):

    def setUp(self):
        super().setUp()

        self.user = UserFactory.create()

        self.company = CompanyFactory.create(
            user=self.user,
        )
