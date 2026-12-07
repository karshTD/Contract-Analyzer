import pandas as pd
import faiss
import numpy as np
import os
import pickle
from sentence_transformers import SentenceTransformer

# Container path: compose mounts ./data:/data:ro — keep this exact path.
CSV_PATH = os.environ.get("COMPLAINTS_CSV", "/data/complaints.csv")
FAISS_INDEX_PATH = "/app/faiss_data/faiss_index.bin"
FAISS_METADATA_PATH = "/app/faiss_data/faiss_metadata.pkl"
MAX_ROWS = 50000
BATCH_SIZE = 500
MODEL_NAME = "all-MiniLM-L6-v2"
REQUIRED_COLUMNS = ["Consumer complaint narrative", "Product", "Issue"]

def run_ingestion():
    print("[Ingest] Loading complaints CSV...")
    if not os.path.exists(CSV_PATH):
        raise FileNotFoundError(
            f"Complaints CSV not found at {CSV_PATH}. "
            "Mount the data volume (./data:/data:ro) with complaints.csv inside."
        )

    df = pd.read_csv(
        CSV_PATH,
        usecols=REQUIRED_COLUMNS,
        nrows=MAX_ROWS
    )
    df = df.dropna(subset=["Consumer complaint narrative"])
    df = df[df["Consumer complaint narrative"].str.strip() != ""]
    df = df.reset_index(drop=True)

    print(f"[Ingest] {len(df)} complaints with narratives found")

    if len(df) == 0:
        raise ValueError(
            f"No usable complaint narratives in {CSV_PATH} — nothing to index."
        )

    texts = df["Consumer complaint narrative"].tolist()
    products = df["Product"].fillna("Unknown").tolist()
    issues = df["Issue"].fillna("Unknown").tolist()

    print("[Ingest] Loading embedding model...")
    model = SentenceTransformer(MODEL_NAME)

    print("[Ingest] Embedding complaints in batches...")
    all_embeddings = []

    for i in range(0, len(texts), BATCH_SIZE):
        batch = texts[i:i + BATCH_SIZE]
        if not batch:
            continue
        embeddings = model.encode(batch, show_progress_bar=False)
        all_embeddings.append(np.asarray(embeddings))
        print(f"[Ingest] Processed {min(i + BATCH_SIZE, len(texts))}/{len(texts)}")

    if not all_embeddings:
        raise ValueError("Embedding produced no vectors — nothing to index.")

    all_embeddings = np.vstack(all_embeddings).astype("float32")
    if all_embeddings.shape[0] != len(texts):
        raise ValueError(
            f"Embedding count mismatch: {all_embeddings.shape[0]} vectors "
            f"for {len(texts)} texts."
        )

    print("[Ingest] Building FAISS index...")
    dimension = all_embeddings.shape[1]
    index = faiss.IndexFlatL2(dimension)
    index.add(all_embeddings)
    os.makedirs("/app/faiss_data", exist_ok=True)
    faiss.write_index(index, FAISS_INDEX_PATH)

    metadata = [
        {"text": texts[i], "product": products[i], "issue": issues[i]}
        for i in range(len(texts))
    ]
    with open(FAISS_METADATA_PATH, "wb") as f:
        pickle.dump(metadata, f)

    print(f"[Ingest] FAISS index saved — {index.ntotal} vectors")
    print("[Ingest] ✅ Ingestion complete!")

if __name__ == "__main__":
    run_ingestion()