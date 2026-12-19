"""Provider-neutral AI contracts and registration foundation for XenoX."""

from .capabilities import (
    CapabilityNote,
    CapabilityRequirements,
    CapabilityResolution,
    CapabilityResolutionError,
    CapabilitySet,
    CapabilitySupport,
    CapabilityValue,
    ModelCapability,
    resolve_capabilities,
)
from .catalog import CatalogProvider, ProviderCatalog
from .configuration import AIConfiguration, AIProfile
from .content import (
    AudioDirection,
    AudioEncoding,
    AudioFrame,
    AudioSampleFormat,
    ContentRole,
    ContentTurn,
    ImagePart,
    MediaSource,
    TextPart,
    VideoPart,
)
from .credentials import (
    CredentialReadiness,
    CredentialReadinessReport,
    CredentialReadinessResult,
    CredentialReference,
    CredentialResolver,
    check_credential_readiness,
)
from .errors import (
    ProviderError,
    ProviderErrorCategory,
    ProviderErrorNormalizer,
    ProviderOperation,
    normalize_unclassified_provider_error,
)
from .events import (
    AudioReceived,
    CompletionReason,
    ErrorOccurred,
    ResponseCompleted,
    ResumeScope,
    ResumeState,
    ResumptionStateUpdated,
    SessionClosed,
    TextChannel,
    TextDelta,
    ToolCallsRequested,
    TranscriptReceived,
    TranscriptSource,
    TurnCompleted,
)
from .identifiers import ModelId, ProfileId, ProviderId, SessionKind
from .metadata import (
    ApiFamily,
    CatalogProvenance,
    CatalogVersion,
    ContextLimits,
    CredentialRequirement,
    EndpointPolicy,
    IntegrationKind,
    ModelDescriptor,
    ProviderDescriptor,
)
from .registry import (
    ProviderAdapter,
    ProviderRegistration,
    ProviderRegistry,
    ProviderResolver,
    ProviderSelection,
    ResolvedProviderSelection,
)
from .resolution import ExplicitResolutionResult, ExplicitSelectionResolver
from .sessions import (
    AISession,
    AudioStreamConfiguration,
    GenerationRequest,
    GenerationResult,
    ProviderSession,
    RealtimeSession,
    RequestResponseSession,
    SessionCreateRequest,
    SessionInfo,
    StreamingGenerationSession,
    TranscriptionConfiguration,
)
from .tools import (
    ToolCall,
    ToolDeclaration,
    ToolExecutionBehavior,
    ToolResult,
    ToolResultDelivery,
)

__all__ = [name for name in globals() if not name.startswith("_")]
