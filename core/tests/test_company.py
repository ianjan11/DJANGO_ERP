
from django.test import TestCase

from tests.factories.company_factory import CompanyFactory
from tests.factories.user_factory import UserFactory


class CompanyCreationTests(TestCase):

    def setUp(self):
        self.user = UserFactory.create()

    def test_user_creation(self):
        self.assertIsNotNone(self.user.pk)
        self.assertTrue(self.user.is_active)
        self.assertTrue(self.user.check_password("TestPassword123!"))

    def test_company_creation(self):
        company = CompanyFactory.create(
            user=self.user,
            name="JANI GENERAL ENTERPRISES",
        )

        self.assertIsNotNone(company.pk)

        self.assertEqual(
            company.name,
            "JANI GENERAL ENTERPRISES",
        )

        self.assertTrue(company.is_active)

    def test_company_partner_creation(self):
        company = CompanyFactory.create(
            user=self.user,
            name="JANI GENERAL ENTERPRISES",
        )

        self.assertIsNotNone(company.partner)

        self.assertEqual(
            company.partner.name,
            company.name,
        )

    def test_company_membership_creation(self):
        company = CompanyFactory.create(
            user=self.user,
        )

        self.assertTrue(
            self.user.company_memberships.filter(
                company=company
            ).exists()
        )

    def test_multiple_companies_have_unique_codes(self):
        company1 = CompanyFactory.create(user=self.user)
        company2 = CompanyFactory.create(user=self.user)

        self.assertNotEqual(
            company1.code,
            company2.code,
        )
