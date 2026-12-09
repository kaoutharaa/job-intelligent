# Databricks notebook source
# MAGIC %md
# MAGIC # 03 — Gold: unified, deduplicated, clustered jobs table
# MAGIC
# MAGIC PySpark port of `silver_to_gold()` in `scrapers/eda_pipeline.py`.
# MAGIC
# MAGIC | pandas / Postgres                          | Databricks                                                   |
# MAGIC |--------------------------------------------|--------------------------------------------------------------|
# MAGIC | `pd.concat([silver_linkedin, silver_ft])`  | `unionByName(..., allowMissingColumns=True)`                 |
# MAGIC | `drop_duplicates(subset=["job_url"])`      | `dropDuplicates(["job_url"])`                                |
# MAGIC | `to_sql("gold_jobs", replace)`             | `CREATE OR REPLACE TABLE ... CLUSTER BY` (history kept)      |
# MAGIC | B-tree indexes on category, location, ...  | Liquid clustering + `OPTIMIZE` (data skipping on those cols) |

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace")
catalog = dbutils.widgets.get("catalog")
gold_table = f"{catalog}.gold.jobs"

# COMMAND ----------

from functools import reduce
from pyspark.sql import functions as F

silver_tables = [f"{catalog}.silver.{s}" for s in ["linkedin", "france_travail"]]
dfs = [spark.table(t) for t in silver_tables if spark.catalog.tableExists(t)]

if not dfs:
    dbutils.notebook.exit("No silver data found — gold not updated.")

unioned = reduce(lambda a, b: a.unionByName(b, allowMissingColumns=True), dfs)
gold = unioned.dropDuplicates(["job_url"]).drop("processed_at")

print(f"[gold] union: {unioned.count()} rows → dedup by job_url: {gold.count()} rows")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Write with liquid clustering
# MAGIC Delta has no B-tree indexes. Instead, `CLUSTER BY` co-locates rows with the same
# MAGIC `category` / `location` in the same files, and Delta stores min/max stats per file,
# MAGIC so a query like `WHERE category = 'Data & AI'` skips the files that can't match
# MAGIC (*data skipping*). It replaces the older `OPTIMIZE ... ZORDER BY`.

# COMMAND ----------

gold.createOrReplaceTempView("gold_staging")

spark.sql(f"""
    CREATE OR REPLACE TABLE {gold_table}
    CLUSTER BY (category, location)
    COMMENT 'Gold: unified job postings from LinkedIn + France-Travail, one row per job_url'
    AS SELECT *, current_timestamp() AS processed_at FROM gold_staging
""")

spark.sql(f"OPTIMIZE {gold_table}")   # compacts small files and applies clustering

# COMMAND ----------

# MAGIC %md
# MAGIC ## Data quality checks
# MAGIC The job fails (and the scheduled Job is marked red) if Gold is broken.

# COMMAND ----------

g = spark.table(gold_table)
total = g.count()
distinct_urls = g.select("job_url").distinct().count()
empty_urls = g.filter(F.col("job_url") == "").count()

assert total > 0, "Gold is empty"
assert total == distinct_urls, f"Duplicate job_url in gold: {total - distinct_urls}"
assert empty_urls == 0, f"{empty_urls} rows with empty job_url"
print(f"[gold] {gold_table}: {total} rows, all checks passed ✅")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Summary (same as the pandas version's printout)

# COMMAND ----------

display(g.groupBy("source").count())

# COMMAND ----------

display(g.groupBy("category").count().orderBy(F.desc("count")))

# COMMAND ----------

display(g.groupBy("location").count().orderBy(F.desc("count")).limit(10))

# COMMAND ----------

# MAGIC %md
# MAGIC ## Time travel
# MAGIC Every run is a new version. Read any previous version of Gold:

# COMMAND ----------

display(spark.sql(f"DESCRIBE HISTORY {gold_table}").select("version", "timestamp", "operation"))

# COMMAND ----------

first_version = spark.sql(f"DESCRIBE HISTORY {gold_table}").agg(F.min("version")).first()[0]
old = spark.sql(f"SELECT * FROM {gold_table} VERSION AS OF {first_version}")
print(f"[gold] version {first_version}: {old.count()} rows  |  current: {total} rows")
