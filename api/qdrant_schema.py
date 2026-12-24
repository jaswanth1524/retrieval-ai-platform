"""Qdrant collection schema and compatibility checks."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from threading import Lock
from weakref import WeakKeyDictionary

import grpc
from qdrant_client import QdrantClient, models
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from api.settings import AppSettings
from api.workspaces import workspace_of

logger = logging.getLogger(__name__)

EMBEDDING_MODEL_TAG_KEY = "embedding_model_tag"
PAYLOAD_INDEXES: tuple[tuple[str, models.PayloadSchemaType], ...] = (
    ("filename", models.PayloadSchemaType.KEYWORD),
    ("page", models.PayloadSchemaType.INTEGER),
    ("section", models.PayloadSchemaType.KEYWORD),
    ("chunk_id", models.PayloadSchemaType.KEYWORD),
    ("chunk_ordinal", models.PayloadSchemaType.INTEGER),
    # Question scope by document tag (PATCH /documents/{filename}/tags).
    ("tags", models.PayloadSchemaType.KEYWORD),
    # Narrowing by page range (a passage crossing a page break) and upload date. Added
    # to an existing collection in place at startup (ensure_payload_indexes).
    ("page_end", models.PayloadSchemaType.INTEGER),
    ("uploaded_at", models.PayloadSchemaType.FLOAT),
    ("doc_date", models.PayloadSchemaType.FLOAT),
    # The duplicate check after an ingest (another document with the same bytes).
    ("content_sha256", models.PayloadSchemaType.KEYWORD),
)


class CollectionSchemaError(RuntimeError):
    """Raised when an existing Qdrant collection does not match DocRAG's schema."""


class WorkspaceGoneError(CollectionSchemaError):
    """A workspace's collection doesn't exist: the workspace was deleted, possibly while
    this request or job was under way. Only creating the workspace (``POST
    /workspaces``, ``WATCH_WORKSPACE`` at startup) makes its collection; anything else
    finding it missing is refused (404) rather than bringing the workspace back.
    """


def check_dense_dimension(size: int, settings: AppSettings) -> None:
    """Refuse a dense vector whose size isn't the collection's configured one.

    A wrong ``QDRANT_DENSE_VECTOR_SIZE`` otherwise surfaced as Qdrant rejecting the
    upsert, reported as "Indexing failed ... retry the upload" — advice no retry follows.
    """

    expected = int(settings.qdrant_dense_vector_size)
    if size != expected:
        raise CollectionSchemaError(
            f"The dense embedding model '{settings.dense_embedding_model}' produces "
            f"{size}-dimensional vectors, but QDRANT_DENSE_VECTOR_SIZE is {expected}. "
            f"Set QDRANT_DENSE_VECTOR_SIZE={size} (with a new QDRANT_COLLECTION, since "
            "an existing collection's vector size can't change)."
        )


class VectorStoreUnavailableError(RuntimeError):
    """Raised when Qdrant cannot be reached (connection refused, timeout, DNS, ...).

    Distinct from ``CollectionSchemaError``: this is an infra/connectivity failure,
    not a schema mismatch, so it maps to a 503 rather than a 409.
    """


# What an operator does about an index built for another embedding setup. Listing,
# deleting, tagging and exporting still work on it; questions and uploads don't.
RECOVERY_HINT = (
    "Questions and uploads are refused until the index matches the configuration. "
    "Either restore the previous embedding settings, or rebuild the index: download a "
    "backup (GET /export), delete every document, then restore the backup (POST /import) "
    "— or delete every document and upload them again."
)
# The same without the backup route: a backup holds the documents themselves only when
# RAW_DOCUMENT_DIR keeps them, and without it "export, delete everything, import"
# deleted the corpus and restored nothing.
RECOVERY_HINT_WITHOUT_ORIGINALS = (
    "Questions and uploads are refused until the index matches the configuration. "
    "Either restore the previous embedding settings, or delete every document and upload "
    "them again. A backup (GET /export) can't rebuild this index: it holds the documents "
    "themselves only when RAW_DOCUMENT_DIR keeps them, and that is not set."
)


def recovery_hint(settings: AppSettings) -> str:
    """The way out of a mismatched index that works with this configuration."""

    return RECOVERY_HINT if settings.raw_document_dir else RECOVERY_HINT_WITHOUT_ORIGINALS


class EmbeddingModelMismatchError(CollectionSchemaError):
    """Raised when the configured embedding model tag differs from collection metadata."""

    def __init__(
        self,
        *,
        collection_name: str,
        expected: str,
        actual: str | None,
        hint: str = RECOVERY_HINT,
    ) -> None:
        self.collection_name = collection_name
        self.expected = expected
        self.actual = actual
        actual_label = actual if actual is not None else "<missing>"
        super().__init__(
            f"Collection '{collection_name}' uses embedding model tag '{actual_label}', "
            f"but the configured tag is '{expected}'. {hint}"
        )


@dataclass(frozen=True)
class CollectionReady:
    """Result returned after checking or creating the Qdrant collection."""

    collection_name: str
    created: bool
    embedding_model_tag: str


def make_qdrant_client(settings: AppSettings) -> QdrantClient:
    """Create a Qdrant client from application settings."""

    return QdrantClient(
        url=settings.qdrant_url,
        prefer_grpc=settings.qdrant_prefer_grpc,
        # Without it the client always dialled 6334, so a host-run API with
        # QDRANT_PREFER_GRPC=true and QDRANT_GRPC_PORT changed couldn't connect.
        grpc_port=int(settings.qdrant_grpc_port),
        api_key=settings.qdrant_api_key.get_secret_value() or None,
        # None (QDRANT_TIMEOUT_SECONDS=0) keeps the client's own default.
        timeout=int(settings.qdrant_timeout_seconds) or None,
    )


def dense_vectors_config(settings: AppSettings) -> dict[str, models.VectorParams]:
    """Return the named dense vector config for the DocRAG collection."""

    return {
        settings.qdrant_dense_vector_name: models.VectorParams(
            size=int(settings.qdrant_dense_vector_size),
            distance=models.Distance.COSINE,
            # Only sent when asked for: Qdrant's own default (in RAM) otherwise.
            on_disk=True if settings.qdrant_vectors_on_disk else None,
        )
    }


def sparse_vectors_config(settings: AppSettings) -> dict[str, models.SparseVectorParams]:
    """Return the named sparse vector config for the DocRAG collection.

    IDF is applied by Qdrant at query time, from the collection's own document
    frequencies: fastembed's BM25 vectors carry only the term-frequency half of the
    formula and are documented to need ``modifier=idf``. Without it the sparse leg
    ranked by term frequency alone, so "the" weighed as much as a rare, distinctive term.
    """

    return {
        settings.qdrant_sparse_vector_name: models.SparseVectorParams(modifier=models.Modifier.IDF)
    }


def quantization_config(settings: AppSettings) -> models.ScalarQuantization | None:
    """QDRANT_QUANTIZATION as Qdrant's collection setting (None: full vectors only)."""

    if settings.qdrant_quantization != "scalar":
        return None
    return models.ScalarQuantization(
        scalar=models.ScalarQuantizationConfig(
            type=models.ScalarType.INT8, quantile=0.99, always_ram=True
        )
    )


def ensure_quantization(
    client: QdrantClient,
    settings: AppSettings,
    collection_info: models.CollectionInfo,
) -> None:
    """Bring an existing collection's quantization in line with QDRANT_QUANTIZATION, in
    place: Qdrant builds (or drops) the int8 copy from the stored vectors."""

    current = collection_info.config.quantization_config
    wanted = quantization_config(settings)
    if (current is None) == (wanted is None):
        return
    client.update_collection(
        collection_name=settings.qdrant_collection,
        quantization_config=wanted if wanted is not None else models.Disabled.DISABLED,
    )
    logger.info(
        "%s scalar quantization on collection %r.",
        "Enabled" if wanted is not None else "Disabled",
        settings.qdrant_collection,
    )


def ensure_vectors_on_disk(
    client: QdrantClient,
    settings: AppSettings,
    collection_info: models.CollectionInfo,
) -> None:
    """Bring an existing collection's dense vector storage in line with
    QDRANT_VECTORS_ON_DISK, in place (Qdrant moves the stored vectors; nothing is
    re-embedded)."""

    vectors = collection_info.config.params.vectors
    params = vectors.get(settings.qdrant_dense_vector_name) if isinstance(vectors, dict) else None
    if params is None:
        return
    wanted = bool(settings.qdrant_vectors_on_disk)
    if bool(params.on_disk) == wanted:
        return
    client.update_collection(
        collection_name=settings.qdrant_collection,
        vectors_config={settings.qdrant_dense_vector_name: models.VectorParamsDiff(on_disk=wanted)},
    )
    logger.info(
        "Dense vectors of collection %r now kept %s.",
        settings.qdrant_collection,
        "on disk" if wanted else "in memory",
    )


def ensure_sparse_idf(
    client: QdrantClient,
    settings: AppSettings,
    collection_info: models.CollectionInfo,
) -> None:
    """Turn on the IDF modifier for a collection created before it was set.

    In place and cheap: the stored vectors are unchanged (IDF is computed at query
    time), so no re-embedding and no ``embedding_model_tag`` bump. Reverting is the
    same call with ``Modifier.NONE``.
    """

    sparse = (collection_info.config.params.sparse_vectors or {}).get(
        settings.qdrant_sparse_vector_name
    )
    if sparse is None or sparse.modifier == models.Modifier.IDF:
        return
    client.update_collection(
        collection_name=settings.qdrant_collection,
        sparse_vectors_config=sparse_vectors_config(settings),
    )
    logger.info(
        "Enabled the IDF modifier on sparse vector %r of collection %r (BM25 scoring).",
        settings.qdrant_sparse_vector_name,
        settings.qdrant_collection,
    )


def collection_metadata(settings: AppSettings) -> dict[str, str]:
    """Return metadata that records the embedding vector space used by the collection."""

    return {
        EMBEDDING_MODEL_TAG_KEY: settings.embedding_model_tag,
        "dense_embedding_model": settings.dense_embedding_model,
        "sparse_embedding_model": settings.sparse_embedding_model,
        "sparse_language": settings.sparse_language,
        "dense_passage_prefix": settings.dense_passage_prefix,
    }


def create_payload_indexes(client: QdrantClient, collection_name: str) -> None:
    """Create payload indexes for source citation metadata."""

    for field_name, field_schema in PAYLOAD_INDEXES:
        client.create_payload_index(
            collection_name=collection_name,
            field_name=field_name,
            field_schema=field_schema,
        )


def ensure_payload_indexes(
    client: QdrantClient,
    collection_name: str,
    collection_info: models.CollectionInfo,
) -> None:
    """Create any required payload index missing from an already-existing collection.

    Guards against a collection left index-less by a crash between
    ``create_collection`` and ``create_payload_indexes`` (they are not atomic).
    Idempotent: local/in-memory Qdrant never reports indexes in ``payload_schema``
    (they are a no-op there per its own warning), so this repairs real deployments
    and is a harmless no-op replay against local/test clients.
    """

    existing = set((collection_info.payload_schema or {}).keys())
    for field_name, field_schema in PAYLOAD_INDEXES:
        if field_name not in existing:
            client.create_payload_index(
                collection_name=collection_name,
                field_name=field_name,
                field_schema=field_schema,
            )


# Per-client cache of already-validated collections, keyed by (collection, embedding
# tag, dense and sparse models) so a config change is never masked by a stale cache
# entry. Only successful readiness is cached; validation failures always re-check
# against Qdrant so a mismatch keeps refusing until it is actually fixed (re-ingest),
# not until restart.
_ReadinessKey = tuple[str, str, str, str]
_readiness_cache: WeakKeyDictionary[QdrantClient, dict[_ReadinessKey, CollectionReady]]
_readiness_cache = WeakKeyDictionary()

# Serializes collection creation across the threadpool FastAPI runs sync dependencies
# in: without this, two concurrent first-ever requests can both see "not exists" and
# both call create_collection, and the loser gets an unhandled error. One process-wide
# lock is deliberately coarse — cold-start collection creation is rare and cheap enough
# that contention is never a real concern.
_ensure_collection_lock = Lock()


def ensure_collection(
    client: QdrantClient,
    settings: AppSettings,
    *,
    strict: bool = True,
    create_workspace: bool = False,
) -> CollectionReady:
    """Create or validate the configured Qdrant collection, caching success per client.

    ``strict=False`` is for reads and deletes, which don't depend on the vector space:
    a collection built for another embedding setup is accepted (never cached), so an
    operator who changed the model can still list, export, re-tag and delete documents
    — the way out — instead of being refused everything. Searching and writing vectors
    stay strict.
    """

    # A missing collection is created for the default workspace; for another one only
    # with create_workspace (see WorkspaceGoneError).
    try:
        return _ensure_collection_strict(client, settings, create_workspace=create_workspace)
    except WorkspaceGoneError:
        raise
    except CollectionSchemaError:
        if strict:
            raise
        return CollectionReady(
            collection_name=settings.qdrant_collection,
            created=False,
            embedding_model_tag=settings.embedding_model_tag,
        )


def recreate_if_empty_and_mismatched(
    client: QdrantClient, settings: AppSettings, *, create_workspace: bool = False
) -> bool:
    """Replace an *empty* collection that doesn't match the configuration; True if it did.

    The last step of the documented recovery: once every document is deleted, the next
    upload or import recreates the collection for the current embedding setup instead
    of being refused forever. A collection with any point left is never touched — the
    mismatch error still refuses the write.
    """

    try:
        _ensure_collection_strict(client, settings, create_workspace=create_workspace)
        return False
    except WorkspaceGoneError:
        raise
    except CollectionSchemaError:
        pass
    collection_name = settings.qdrant_collection
    recreated = False
    with _ensure_collection_lock:
        # Re-validate under the lock: another thread may have rebuilt the collection
        # (or a document may have landed) while this one waited. The delete below is
        # reached only with a mismatch confirmed now and zero points counted after it.
        try:
            if client.collection_exists(collection_name):
                raise_mismatch(client, settings)
        except CollectionSchemaError:
            if client.count(collection_name=collection_name, exact=True).count > 0:
                raise
            logger.warning(
                "Recreating the empty collection %r for the configured embedding setup (%s).",
                collection_name,
                settings.embedding_model_tag,
            )
            client.delete_collection(collection_name)
            _readiness_cache.get(client, {}).pop(_readiness_key(settings), None)
            recreated = True
    # Recreating one that existed a moment ago is not bringing back a deleted workspace.
    _ensure_collection_strict(client, settings, create_workspace=create_workspace or recreated)
    return recreated


def raise_mismatch(client: QdrantClient, settings: AppSettings) -> None:
    """Raise the collection's schema mismatch, if it has one."""

    validate_collection_schema(client.get_collection(settings.qdrant_collection), settings)


def index_compatibility(client: QdrantClient, settings: AppSettings) -> str | None:
    """Why the collection can't serve questions, or None. Never creates or changes it."""

    if _readiness_cache.get(client, {}).get(_readiness_key(settings)) is not None:
        return None
    try:
        if not client.collection_exists(settings.qdrant_collection):
            return None
        raise_mismatch(client, settings)
    except CollectionSchemaError as exc:
        return str(exc)
    except Exception:  # noqa: BLE001 - reachability is reported separately
        logger.debug("Could not read the collection for readiness.", exc_info=True)
    return None


def _readiness_key(settings: AppSettings) -> _ReadinessKey:
    return (
        settings.qdrant_collection,
        settings.embedding_model_tag,
        settings.dense_embedding_model,
        settings.sparse_embedding_model,
    )


def _ensure_collection_strict(
    client: QdrantClient, settings: AppSettings, *, create_workspace: bool = False
) -> CollectionReady:
    cache_key = _readiness_key(settings)
    cached = _readiness_cache.get(client, {}).get(cache_key)
    if cached is not None:
        return cached

    with _ensure_collection_lock:
        # Re-check inside the lock: another thread may have finished while we waited.
        cached = _readiness_cache.get(client, {}).get(cache_key)
        if cached is not None:
            return cached
        ready = _ensure_collection_uncached(client, settings, create_workspace)
        _readiness_cache.setdefault(client, {})[cache_key] = ready
        return ready


def forget_collection(client: QdrantClient, settings: AppSettings) -> None:
    """Drop the cached readiness of one collection, so the next call re-checks Qdrant."""

    with _ensure_collection_lock:
        _readiness_cache.get(client, {}).pop(_readiness_key(settings), None)


def clear_readiness_cache() -> None:
    """Clear the process-wide collection-readiness cache (used by tests)."""

    _readiness_cache.clear()


def _ensure_collection_uncached(
    client: QdrantClient, settings: AppSettings, create_workspace: bool = False
) -> CollectionReady:
    """Create or validate the configured Qdrant collection against Qdrant itself."""

    try:
        return _ensure_collection_against_qdrant(client, settings, create_workspace)
    except ResponseHandlingException as exc:
        # The cause (the URL it tried, a socket error) stays in the log.
        logger.warning("Qdrant is unreachable.", exc_info=True)
        raise VectorStoreUnavailableError("Qdrant is unreachable.") from exc


def _ensure_collection_against_qdrant(
    client: QdrantClient, settings: AppSettings, create_workspace: bool = False
) -> CollectionReady:
    """Create or validate the collection, letting connection failures propagate."""

    collection_name = settings.qdrant_collection
    if not client.collection_exists(collection_name):
        workspace = workspace_of(settings)
        if workspace and not create_workspace:
            raise WorkspaceGoneError(f"No workspace named '{workspace}'.")
        try:
            client.create_collection(
                collection_name=collection_name,
                vectors_config=dense_vectors_config(settings),
                sparse_vectors_config=sparse_vectors_config(settings),
                metadata=collection_metadata(settings),
                quantization_config=quantization_config(settings),
            )
            create_payload_indexes(client, collection_name)
            return CollectionReady(
                collection_name=collection_name,
                created=True,
                embedding_model_tag=settings.embedding_model_tag,
            )
        except (UnexpectedResponse, grpc.RpcError):
            # A concurrent process (a separate server instance, outside this
            # in-process lock's reach) may have created it between our exists-check
            # and this call. Over gRPC, which compose uses, the refusal is an RpcError:
            # not caught, it failed the request or backup of the server that lost.
            # Fall through to validation only if it genuinely exists now; otherwise
            # this was a real failure.
            if not client.collection_exists(collection_name):
                raise

    collection_info = client.get_collection(collection_name)
    validate_collection_schema(collection_info, settings)
    ensure_payload_indexes(client, collection_name, collection_info)
    ensure_sparse_idf(client, settings, collection_info)
    ensure_quantization(client, settings, collection_info)
    ensure_vectors_on_disk(client, settings, collection_info)
    return CollectionReady(
        collection_name=collection_name,
        created=False,
        embedding_model_tag=settings.embedding_model_tag,
    )


def validate_collection_schema(
    collection_info: models.CollectionInfo,
    settings: AppSettings,
) -> None:
    """Validate vector names, dense dimensions, sparse config, and embedding tag."""

    hint = recovery_hint(settings)

    metadata = read_collection_metadata(collection_info)
    actual_tag = metadata.get(EMBEDDING_MODEL_TAG_KEY)
    if actual_tag != settings.embedding_model_tag:
        raise EmbeddingModelMismatchError(
            collection_name=settings.qdrant_collection,
            expected=settings.embedding_model_tag,
            actual=actual_tag,
            hint=hint,
        )

    # The tag is set by hand, so a changed dense model with the tag left alone would
    # embed questions in another vector space than the stored points. A collection
    # created before the model name was recorded is accepted.
    actual_dense = metadata.get("dense_embedding_model")
    if actual_dense is not None and actual_dense != settings.dense_embedding_model:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' uses dense embedding model "
            f"'{actual_dense}', but the configured model is "
            f"'{settings.dense_embedding_model}'. {hint}"
        )

    # The dense-only tag does not capture the sparse model, but changing it also
    # invalidates the stored vectors. Validate the recorded sparse model too.
    actual_sparse = metadata.get("sparse_embedding_model")
    if actual_sparse != settings.sparse_embedding_model:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' uses sparse embedding model "
            f"'{actual_sparse if actual_sparse is not None else '<missing>'}', but the "
            f"configured model is '{settings.sparse_embedding_model}'. {hint}"
        )

    # Recorded since the multilingual profile; a collection without them was built with
    # the defaults (English stemming, no passage prefix), so a missing value means those.
    for key, default, label in (
        ("sparse_language", "english", "a BM25 stemmer language"),
        ("dense_passage_prefix", "", "a dense passage prefix"),
    ):
        actual = metadata.get(key, default)
        expected = str(getattr(settings, key))
        if key == "sparse_language":
            # Normalized as AppSettings normalizes it: a collection recorded as
            # "English" (or "") before that was in place is the same English index.
            actual = str(actual).strip().lower() or default
        if actual != expected:
            raise CollectionSchemaError(
                f"Collection '{settings.qdrant_collection}' was indexed with {label} of "
                f"{actual!r}, but the configured one is {expected!r}. {hint}"
            )

    params = collection_info.config.params
    vectors = params.vectors
    if not isinstance(vectors, dict) or settings.qdrant_dense_vector_name not in vectors:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' is missing dense vector "
            f"'{settings.qdrant_dense_vector_name}'. {hint}"
        )

    dense_config = vectors[settings.qdrant_dense_vector_name]
    if dense_config.size != settings.qdrant_dense_vector_size:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' dense vector size is "
            f"{dense_config.size}, expected {settings.qdrant_dense_vector_size}. "
            f"{hint}"
        )
    if dense_config.distance != models.Distance.COSINE:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' dense vector distance is "
            f"{dense_config.distance}, expected {models.Distance.COSINE}. {hint}"
        )

    sparse_vectors = params.sparse_vectors or {}
    if settings.qdrant_sparse_vector_name not in sparse_vectors:
        raise CollectionSchemaError(
            f"Collection '{settings.qdrant_collection}' is missing sparse vector "
            f"'{settings.qdrant_sparse_vector_name}'. {hint}"
        )


def read_collection_metadata(collection_info: models.CollectionInfo) -> dict[str, str]:
    """Read collection metadata across qdrant-client response shapes."""

    metadata = getattr(collection_info.config, "metadata", None)
    if isinstance(metadata, dict):
        return {str(key): str(value) for key, value in metadata.items()}

    dumped = collection_info.model_dump()
    dumped_metadata = dumped.get("metadata")
    if isinstance(dumped_metadata, dict):
        return {str(key): str(value) for key, value in dumped_metadata.items()}

    config = dumped.get("config")
    if isinstance(config, dict):
        config_metadata = config.get("metadata")
        if isinstance(config_metadata, dict):
            return {str(key): str(value) for key, value in config_metadata.items()}

    return {}
