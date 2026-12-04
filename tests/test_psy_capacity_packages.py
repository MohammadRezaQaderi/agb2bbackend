import pytest

from helper.constants import PACKAGES_DATA, PSY_PACKAGE_TITLES
from helper.db.sqlalchemy.queries import accounts
from helper.db.sqlalchemy.models import CapacityPackage
from helper.db.sqlalchemy.queries.students import create_capacity_with_packages
from quiz_packages.psy.generated_manifest import PACKAGE_NAMES


class RecordingSession:
    def __init__(self):
        self.added = []

    def add(self, value):
        self.added.append(value)

    def flush(self):
        return None


def test_all_generated_psy_packages_are_registered():
    assert set(PACKAGE_NAMES) == set(PSY_PACKAGE_TITLES)
    assert all(package_name in PACKAGES_DATA for package_name in PACKAGE_NAMES)


def test_every_package_starts_with_one_capacity_when_initialized_for_signup():
    session = RecordingSession()
    package_names = list(PACKAGES_DATA)

    create_capacity_with_packages(
        session=session,
        user_id=42,
        package_names=package_names,
        initial_allowed_packages=set(package_names),
    )

    packages = {item.package_name: item for item in session.added if isinstance(item, CapacityPackage)}
    assert set(packages) == set(PACKAGES_DATA)
    assert all(packages[name].allowed == 1 for name in package_names)
    assert all(packages[name].total_allowed == 1 for name in package_names)
    assert all(packages[name].used == 0 for name in package_names)


@pytest.mark.parametrize(
    ("role", "request_data"),
    [
        ("ins", {"name": "Institute"}),
        ("sch", {"name": "School"}),
        ("ocon", {"first_name": "Owner", "last_name": "Consultant", "sex": 1}),
    ],
)
def test_signup_grants_one_unit_of_every_package_for_each_signup_role(monkeypatch, role, request_data):
    captured = {}
    monkeypatch.setattr(queries.accounts, "create_user", lambda **kwargs: 42)
    monkeypatch.setattr(queries.accounts, "create_institute_profile", lambda **kwargs: None)
    monkeypatch.setattr(queries.accounts, "create_school_profile", lambda **kwargs: None)
    monkeypatch.setattr(queries.accounts, "create_owner_consultant_profile", lambda **kwargs: None)
    monkeypatch.setattr(
        queries.accounts,
        "create_capacity_with_packages",
        lambda **kwargs: captured.update(kwargs),
    )

    result = accounts.create_signup_account(
        session=RecordingSession(),
        phone="09120000000",
        encrypted_password="hashed",
        role=role,
        request_data=request_data,
        package_names=list(PACKAGES_DATA),
    )

    assert result == 42
    assert captured["package_names"] == list(PACKAGES_DATA)
    assert captured["initial_allowed_packages"] == set(PACKAGES_DATA)
