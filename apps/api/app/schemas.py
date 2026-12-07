from __future__ import annotations

from typing import Annotated, Any, List

from pydantic import BaseModel, Field, StringConstraints, field_validator
from reelix_core.types import MediaType, QueryFilter
from reelix_user.taste.schemas import TasteProfileMeta
from reelix_watchlist.schemas import WatchStatus, WatchlistKey
from reelix_user.interactions.schemas import InteractionType

# Request-side bounds. These only constrain what clients may send; response
# models are untouched so the frontend contract is unchanged.
# Session ids are UUIDs; query ids are "<session uuid>_<epoch ms>".
ID_PATTERN = r"^[A-Za-z0-9_-]+$"
ClientId = Annotated[str, StringConstraints(min_length=1, max_length=128, pattern=ID_PATTERN)]
ShortText = Annotated[str, StringConstraints(max_length=500)]
UrlText = Annotated[str, StringConstraints(max_length=2048)]
LongText = Annotated[str, StringConstraints(max_length=10_000)]
Year = Annotated[int, Field(ge=1870, le=2100)]
MediaIdInt = Annotated[int, Field(ge=1, le=2_147_483_647)]


class ChatMessage(BaseModel):
    role: ShortText
    content: LongText


class DeviceInfo(BaseModel):
    device_type: ShortText | None = None
    platform: ShortText | None = None
    user_agent: Annotated[str, StringConstraints(max_length=1024)] | None = None


class DiscoverRequest(BaseModel):
    media_type: MediaType = MediaType.MOVIE
    page: int = Field(1, ge=1, le=10_000)
    page_size: int = Field(20, ge=1, le=100)
    query_filters: QueryFilter = Field(default_factory=QueryFilter)
    include_llm_why: bool = True  # if true, returns markdown “why” in JSON
    session_id: ClientId
    query_id: ClientId
    device_info: DeviceInfo | None = None


class InteractiveRequest(BaseModel):
    media_type: MediaType = MediaType.MOVIE
    query_text: str = Field(
        ...,
        max_length=2000,
        examples=[
            "Mind-bending sci-fi with philosophical undertones and existential stakes"
        ],
    )
    # history: List[ChatMessage] | None = Field(default_factory=list, examples=[[]])
    query_filters: QueryFilter = Field(default_factory=QueryFilter)
    session_id: ClientId
    query_id: ClientId
    device_info: DeviceInfo | None = None

    @field_validator("query_text")
    def validate_question(cls, v):
        if not v.strip():
            raise ValueError("Query cannot be empty")
        return v


class ExploreRerunPatch(BaseModel):
    # If field is omitted => keep existing.
    # If field is present as null => clear.
    # If field is present as [] or list => replace with exactly that list.
    providers: list[ShortText] | None = Field(default=None, max_length=100)
    year_range: tuple[Year, Year] | None = Field(default=None)


class ExploreRerunRequest(BaseModel):
    session_id: ClientId
    query_id: ClientId
    device_info: dict | None = None
    patch: ExploreRerunPatch = Field(default_factory=ExploreRerunPatch)


class FinalRec(BaseModel):
    media_id: MediaIdInt
    why: LongText
    imdb_rating: float | None = Field(None, ge=0, le=10)
    rt_rating: int | None = Field(None, ge=0, le=100)
    why_source: Annotated[str, StringConstraints(max_length=32)]  # "cache" or "llm"


class FinalRecsRequest(BaseModel):
    query_id: ClientId
    media_type: MediaType
    final_recs: List[FinalRec] = Field(..., max_length=100)
    endpoint: Annotated[str, StringConstraints(max_length=64)]  # "discovery/for-you", "discovery/explore", etc.


class TasteProfileExistsOut(TasteProfileMeta):
    has_profile: bool = True  # route returns 200 only when it exists


class TasteProfileRebuildRequest(BaseModel):
    media_type: MediaType = MediaType.MOVIE


class UserPreferencesUpsertRequest(BaseModel):
    genres_include: list[ShortText] = Field(default_factory=list, max_length=100)
    keywords_include: list[ShortText] = Field(default_factory=list, max_length=500)


class WatchlistCreateRequest(BaseModel):
    media_id: MediaIdInt
    media_type: MediaType = MediaType.MOVIE
    status: WatchStatus = WatchStatus.WANT
    title: ShortText | None = None
    poster_url: UrlText | None = None
    backdrop_url: UrlText | None = None
    trailer_url: UrlText | None = None
    release_year: Year | None = None
    genres: list[ShortText] | None = Field(None, max_length=50)
    imdb_rating: float | None = Field(None, ge=0, le=10)
    rt_rating: int | None = Field(None, ge=0, le=100)
    why_summary: LongText | None = None
    source: ShortText | None = None


class KeysLookupRequest(BaseModel):
    keys: list[WatchlistKey] = Field(..., min_length=1, max_length=200)


class WatchlistUpdateByIdRequest(BaseModel):
    status: WatchStatus | None = None
    rating: int | None = Field(None, ge=1, le=10)
    notes: LongText | None = None


class InteractionsCreateRequest(BaseModel):
    media_type: MediaType
    media_id: MediaIdInt
    title: ShortText
    event_type: InteractionType
    reaction: Annotated[str, StringConstraints(max_length=32)] | None = None
    value: float | None = Field(None, ge=-100, le=100)
    position: int | None = Field(None, ge=0, le=10_000)
    source: ShortText | None = None
    query_id: ShortText | None = None
    session_id: ShortText | None = None
    context_json: dict[str, Any] | None = None
    idempotency_key: ShortText | None = None
