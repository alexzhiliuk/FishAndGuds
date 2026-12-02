from app.services.mailings import MailingService
from app.services.marketing import (
    MarketingLinkSummary,
    MarketingOverview,
    MarketingService,
    suggest_campaign_code,
)
from app.services.core import (
    ApplicationSettingsService,
    LoyaltyService,
    PurchaseService,
    RestaurantService,
    SyncService,
    RegistrationDocument,
)
from app.services.iiko import (
    CardService,
    CustomerService,
    LoyaltySyncService,
    RestaurantSyncService,
)
from app.services.phone import PhoneNormalizationService
from app.services.registration import (
    RegistrationService,
    RegistrationStart,
    RegistrationSubmission,
)

__all__ = [
    "ApplicationSettingsService",
    "RegistrationDocument",
    "LoyaltyService",
    "PurchaseService",
    "RestaurantService",
    "MailingService",
    "MarketingLinkSummary",
    "MarketingOverview",
    "MarketingService",
    "suggest_campaign_code",
    "SyncService",
    "CardService",
    "CustomerService",
    "LoyaltySyncService",
    "RestaurantSyncService",
    "PhoneNormalizationService",
    "RegistrationService",
    "RegistrationStart",
    "RegistrationSubmission",
]
