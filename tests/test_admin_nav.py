"""The admin's sidebar hides the Community section while the community
features are off; the pages themselves still answer."""

import pytest
from django.urls import reverse


@pytest.mark.django_db
class TestCommunityNav:
    def test_hidden_while_the_features_are_off(self, staff_client, settings):
        settings.SHOW_COMMUNITY_FEATURES = False
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert reverse("siteadmin:campaigns_list") not in body
        assert reverse("siteadmin:campaign_reasons_list") not in body
        assert staff_client.get(reverse("siteadmin:campaigns_list")).status_code == 200

    def test_shown_when_they_are_on(self, staff_client, settings):
        settings.SHOW_COMMUNITY_FEATURES = True
        body = staff_client.get(reverse("siteadmin:dashboard")).content.decode()
        assert reverse("siteadmin:campaigns_list") in body
