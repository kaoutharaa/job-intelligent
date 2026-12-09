# Databricks notebook source
# MAGIC %md
# MAGIC # 01 — Bronze: raw JSON files → Delta tables
# MAGIC
# MAGIC Reads the raw scraped files dropped in the Unity Catalog volume
# MAGIC (`/Volumes/<catalog>/bronze/raw_files/`) and appends them to the Bronze Delta tables.
# MAGIC
# MAGIC | Postgres version (`scrapers/db.py`)          | Databricks version                         |
# MAGIC |----------------------------------------------|--------------------------------------------|
# MAGIC | `INSERT ... ON CONFLICT (job_url) DO NOTHING` | Delta `MERGE ... WHEN NOT MATCHED INSERT`  |
# MAGIC | row-by-row inserts                           | one set-based MERGE per source             |
# MAGIC
# MAGIC Re-running this notebook on the same files inserts 0 rows (idempotent).

# COMMAND ----------

# Parameters: editable at the top of the notebook, and overridable by the Databricks Job.
dbutils.widgets.text("catalog", "workspace")
catalog = dbutils.widgets.get("catalog")
raw_path = f"/Volumes/{catalog}/bronze/raw_files"

# COMMAND ----------

from pyspark.sql import functions as F
from pyspark.sql.types import StructType, StructField, StringType
from delta.tables import DeltaTable

# Raw columns produced by both scrapers. Bronze keeps everything as STRING:
# no parsing here, so a malformed value can never make ingestion fail.
RAW_COLUMNS = [
    "title", "company", "location", "date_posted", "job_url",
    "search_keyword", "scraped_at", "salary", "contract_type", "source",
]
RAW_SCHEMA = StructType([StructField(c, StringType()) for c in RAW_COLUMNS])

# source name -> raw file in the volume
SOURCES = {
    "linkedin":       "bronze_linkedin.json",
    "france_travail": "bronze_france_travail.json",
}

# COMMAND ----------

def file_exists(path: str) -> bool:
    try:
        dbutils.fs.ls(path)
        return True
    except Exception:
        return False


def load_bronze(source: str, file_name: str) -> None:
    path = f"{raw_path}/{file_name}"
    target = f"{catalog}.bronze.{source}"

    if not file_exists(path):
        print(f"[bronze] {path} not found — skipping {source}")
        return

    raw = (
        spark.read.schema(RAW_SCHEMA).json(path)          # explicit schema: no inference
        .withColumn("source_file", F.col("_metadata.file_path"))  # lineage: which file
        .withColumn("ingested_at", F.current_timestamp())
        .filter(F.trim("job_url") != "")
        .dropDuplicates(["job_url"])                     # one row per job inside the batch
    )

    spark.sql(f"""
        CREATE TABLE IF NOT EXISTS {target} (
            {", ".join(f"{c} STRING" for c in RAW_COLUMNS)},
            source_file STRING,
            ingested_at TIMESTAMP
        ) USING DELTA
        COMMENT 'Bronze: raw {source} job postings, one row per job_url'
    """)

    # Equivalent of ON CONFLICT (job_url) DO NOTHING
    (
        DeltaTable.forName(spark, target).alias("t")
        .merge(raw.alias("s"), "t.job_url = s.job_url")
        .whenNotMatchedInsertAll()
        .execute()
    )

    metrics = DeltaTable.forName(spark, target).history(1).select("operationMetrics").first()[0]
    print(
        f"[bronze] {target}: {metrics.get('numTargetRowsInserted', '0')} inserted, "
        f"{spark.table(target).count()} rows total"
    )


for source, file_name in SOURCES.items():
    load_bronze(source, file_name)

# COMMAND ----------

# Every write is a new version of the table: this is the Delta transaction log.
display(spark.sql(f"DESCRIBE HISTORY {catalog}.bronze.france_travail"))
