"""
Minimal RAG layer over Finance policy docs using ChromaDB.

Chunk by markdown ## sections, embed with a TF-IDF vectorizer (scikit-learn)
instead of ChromaDB's default embedding function. Deliberate choice: the
default `onnx_mini_lm_l6_v2` function downloads a model from an external
host on first call, which fails on restricted networks and adds a flaky
external dependency right before a demo. TF-IDF is fully local, deterministic,
and plenty good for a small, keyword-heavy policy doc set. Swap in a real
sentence-embedding model (or an API-based one) later if semantic recall on
paraphrased queries matters more than demo reliability.
"""
import re
import pickle
from pathlib import Path
import chromadb
from chromadb import EmbeddingFunction
from sklearn.feature_extraction.text import TfidfVectorizer

POLICY_DIR = Path(__file__).parent.parent / "data" / "policies"
CHROMA_DIR = Path(__file__).parent / "chroma_db"
VECTORIZER_PATH = Path(__file__).parent / "tfidf_vectorizer.pkl"

COLLECTION_NAME = "finance_policies"


class TfidfEmbeddingFunction(EmbeddingFunction):
    """Fits once at index-build time, then reused (loaded from disk) for queries."""

    def __init__(self, vectorizer: TfidfVectorizer = None):
        self.vectorizer = vectorizer

    def __call__(self, input):
        vecs = self.vectorizer.transform(input)
        return vecs.toarray().tolist()


def _chunk_markdown(text: str, source: str) -> list[dict]:
    """Split on ## headers so each chunk is one coherent policy section."""
    sections = re.split(r"\n(?=## )", text)
    chunks = []
    for i, section in enumerate(sections):
        section = section.strip()
        if not section:
            continue
        chunks.append({"text": section, "source": source, "chunk_id": f"{source}_{i}"})
    return chunks


def build_index():
    all_chunks = []
    for f in POLICY_DIR.glob("*.md"):
        text = f.read_text()
        all_chunks.extend(_chunk_markdown(text, f.stem))

    # Fit TF-IDF on the full corpus, persist the fitted vectorizer so queries
    # later reuse the exact same vocabulary/IDF weights.
    vectorizer = TfidfVectorizer(stop_words="english")
    vectorizer.fit([c["text"] for c in all_chunks])
    with open(VECTORIZER_PATH, "wb") as f:
        pickle.dump(vectorizer, f)

    client = chromadb.PersistentClient(path=str(CHROMA_DIR), settings=_settings())
    try:
        client.delete_collection(COLLECTION_NAME)
    except Exception:
        pass
    collection = client.create_collection(
        COLLECTION_NAME,
        embedding_function=TfidfEmbeddingFunction(vectorizer),
        metadata={"hnsw:space": "cosine"},
    )
    collection.add(
        documents=[c["text"] for c in all_chunks],
        metadatas=[{"source": c["source"]} for c in all_chunks],
        ids=[c["chunk_id"] for c in all_chunks],
    )
    print(f"Indexed {len(all_chunks)} chunks from {len(list(POLICY_DIR.glob('*.md')))} policy docs.")
    return collection


def _settings():
    return chromadb.config.Settings(anonymized_telemetry=False)


def get_collection():
    with open(VECTORIZER_PATH, "rb") as f:
        vectorizer = pickle.load(f)
    client = chromadb.PersistentClient(path=str(CHROMA_DIR), settings=_settings())
    return client.get_or_create_collection(
        COLLECTION_NAME,
        embedding_function=TfidfEmbeddingFunction(vectorizer),
        metadata={"hnsw:space": "cosine"},
    )


def retrieve(query: str, k: int = 3) -> list[dict]:
    if not VECTORIZER_PATH.exists():
        build_index()
    collection = get_collection()
    results = collection.query(query_texts=[query], n_results=k)
    hits = []
    for doc, meta, dist in zip(results["documents"][0], results["metadatas"][0], results["distances"][0]):
        hits.append({"text": doc, "source": meta["source"], "score": 1 - dist})
    return hits


if __name__ == "__main__":
    build_index()
    for hit in retrieve("What's the approval threshold for expenses over 5000 EGP?"):
        print(f"[{hit['source']}] score={hit['score']:.3f}\n{hit['text'][:200]}...\n")
