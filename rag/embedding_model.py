import os
from threading import BoundedSemaphore, Event, Lock

from rag.performance import measure
from rag.retrieval_cache import RetrievalCache, public_query_key, setting


MODEL_NAME = "all-MiniLM-L6-v2"
_model = None
_load_lock = Lock()
_ready = Event()
_cpu_count = os.cpu_count() or 1
_inference_slots = 1 if _cpu_count < 4 else 2
_inference = BoundedSemaphore(_inference_slots)
_queries = RetrievalCache("query_embedding_cache", setting("LDRP_EMBEDDING_CACHE_SIZE", 512, 4096),
                          setting("LDRP_EMBEDDING_CACHE_TTL", 900, 86400))


def get_embedding_model():
    global _model
    with _load_lock:
        if _model is None:
            from sentence_transformers import SentenceTransformer
            import torch

            # Small MiniLM batches do not benefit from a full CPU thread pool.
            torch.set_num_threads(min(torch.get_num_threads(), 4, max(1, _cpu_count // _inference_slots)))
            try:
                _model = SentenceTransformer(MODEL_NAME, local_files_only=True)
            except OSError:
                # A fresh installation can still download the model on first use.
                _model = SentenceTransformer(MODEL_NAME)
        return _model


def encode_texts(texts):
    with measure("embedding_ms"), _inference:
        vectors = get_embedding_model().encode(
            texts, convert_to_numpy=True, show_progress_bar=False
        ).astype("float32", copy=False)
        _ready.set()
        return vectors


def embeddings_ready():
    return _ready.is_set()


def encode_query(question):
    """Reuse embeddings for standalone public institutional searches only."""
    def encode():
        vector = encode_texts([question])
        vector.setflags(write=False)
        return vector

    return _queries.compute(public_query_key(question), encode)
