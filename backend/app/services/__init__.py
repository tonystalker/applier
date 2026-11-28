"""Application and infrastructure service integrations (Part 3+)."""

from app.services.contact_waterfall import (
    ApolloProvider,
    BytemineProvider,
    CareerPageContactScraper,
    ContactEnrichmentProvider,
    ContactWaterfallService,
    EmailVerifier,
    HTTPEmailVerifier,
    HunterProvider,
    ProspeoProvider,
)
from app.services.discovery_connectors import (
    DiscoveryConnectorError,
    ExaSearchConnector,
    FundingFeedIngestor,
    ProductHuntIngestor,
    SharedDiscoveryService,
    StartupDiscoveryConnector,
    StartupFeedIngestor,
    YCDirectoryIngestor,
    parse_exa_monitor_payload,
    verify_exa_webhook_signature,
)
from app.services.matching import StartupMatchingService
from app.services.query_generator import SynthesizedQueryGenerator

__all__ = [
    "ApolloProvider",
    "BytemineProvider",
    "CareerPageContactScraper",
    "ContactEnrichmentProvider",
    "ContactWaterfallService",
    "DiscoveryConnectorError",
    "EmailVerifier",
    "ExaSearchConnector",
    "FundingFeedIngestor",
    "HTTPEmailVerifier",
    "HunterProvider",
    "ProductHuntIngestor",
    "ProspeoProvider",
    "SharedDiscoveryService",
    "StartupDiscoveryConnector",
    "StartupFeedIngestor",
    "StartupMatchingService",
    "SynthesizedQueryGenerator",
    "YCDirectoryIngestor",
    "parse_exa_monitor_payload",
    "verify_exa_webhook_signature",
]
