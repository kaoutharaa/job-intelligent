# Databricks notebook source
# MAGIC %md
# MAGIC # 02 — Silver: clean & standardize each source (PySpark)
# MAGIC
# MAGIC PySpark port of `transform_bronze()` in `scrapers/eda_pipeline.py`.
# MAGIC Each pandas row-by-row `.apply()` becomes a native Spark column expression,
# MAGIC so the work runs distributed and is optimized by Spark (no Python UDFs).
# MAGIC
# MAGIC | pandas (`eda_pipeline.py`)                  | PySpark (this notebook)                                     |
# MAGIC |---------------------------------------------|-------------------------------------------------------------|
# MAGIC | `clean_text` → `str(val).strip()`           | `coalesce(trim(col), '')`                                   |
# MAGIC | `standardize_title` → loop of `re.match`    | one chained `when(rlike('^…'))` expression                  |
# MAGIC | `normalize_location` → `split(',')[0]`      | `split(col, ',')[0]`                                        |
# MAGIC | `parse_date` → `pd.to_datetime`             | `try_to_timestamp` (bad value → NULL, never a crash)        |
# MAGIC | `extract_skills` → list comprehension       | `filter(array(skills), s -> text contains s)`               |
# MAGIC | `categorize` → if / any(...)                | chained `when(... contains ...)`                            |
# MAGIC | `drop_duplicates(title, company, location)` | `dropDuplicates([...])`                                     |
# MAGIC | `to_sql(if_exists="replace")`               | Delta `overwrite` (old versions kept for time travel)       |

# COMMAND ----------

dbutils.widgets.text("catalog", "workspace")
catalog = dbutils.widgets.get("catalog")

# COMMAND ----------

from functools import reduce
from pyspark.sql import DataFrame, Column
from pyspark.sql import functions as F

# Same reference data as scrapers/eda_pipeline.py (keep both in sync).
SKILLS_LIST = [
    "python", "sql", "spark", "hadoop", "kafka", "airflow", "dbt",
    "power bi", "tableau", "excel", "docker", "kubernetes",
    "aws", "azure", "gcp", "tensorflow", "pytorch", "scikit-learn",
    "pandas", "numpy", "mlflow", "fastapi", "flask", "django",
    "react", "node", "java", "scala", "git", "linux",
    "postgresql", "mongodb", "redis", "elasticsearch",
]

TITLE_MAP = {
    r"data scien.*":       "Data Scientist",
    r"data engin.*":       "Data Engineer",
    r"data analy.*":       "Data Analyst",
    r"machine learn.*":    "ML Engineer",
    r"deep learn.*":       "ML Engineer",
    r"mlops.*":            "MLOps Engineer",
    r"bi anal.*":          "BI Analyst",
    r"business intel.*":   "BI Analyst",
    r"data arch.*":        "Data Architect",
    r"nlp.*":              "NLP Engineer",
    r"computer vision.*":  "Computer Vision Engineer",
    r"ai engin.*":         "AI Engineer",
    r"software engin.*":   "Software Engineer",
    r"backend.*":          "Backend Developer",
    r"frontend.*":         "Frontend Developer",
    r"full.?stack.*":      "Full Stack Developer",
    r"devops.*":           "DevOps Engineer",
    r"cloud engin.*":      "Cloud Engineer",
    r"cybersec.*":         "Cybersecurity Engineer",
    r"security anal.*":    "Security Analyst",
    r"product manag.*":    "Product Manager",
    r"scrum.*":            "Scrum Master",
    r"ing.nieur.*data.*":  "Data Engineer",
    r"analyste.*data.*":   "Data Analyst",
    r"chef.*projet.*":     "Project Manager",
    r"d.veloppeur.*":      "Software Developer",
    r"consultant.*data.*": "Data Consultant",
}

# Checked in order; first match wins (same order as categorize() in pandas).
CATEGORIES = [
    ("Data & AI",      ["data", "ml", "ai", "nlp", "bi ", "analyst", "machine"]),
    ("DevOps & Cloud", ["devops", "cloud", "sre", "platform", "infra", "kubernetes"]),
    ("Cybersecurity",  ["security", "cyber", "soc", "pentest"]),
    ("Software Dev",   ["software", "developer", "backend", "frontend", "full"]),
    ("Management",     ["product", "project", "scrum", "manager", "chef"]),
    ("IT & Systems",   ["network", "system", "linux", "admin", "it "]),
]

SILVER_COLUMNS = [
    "title", "title_raw", "company", "location", "date_posted",
    "job_url", "search_keyword", "scraped_at", "salary",
    "contract_type", "skills", "category", "source", "processed_at",
]

# COMMAND ----------

# MAGIC %md
# MAGIC ## Transformations as column expressions
# MAGIC Each function returns a `Column` (a recipe), not data: Spark only computes
# MAGIC when the table is written. This is *lazy evaluation*.

# COMMAND ----------

def clean_text(col: str) -> Column:
    return F.coalesce(F.trim(F.col(col)), F.lit(""))


def standardize_title(title: Column) -> Column:
    t = F.lower(title)
    # re.match() anchors at the start of the string, hence '^'.
    # Build: when(p1, v1).when(p2, v2)... .otherwise(initcap(title))
    expr = F
    for pattern, standard in TITLE_MAP.items():
        expr = expr.when(t.rlike(f"^(?:{pattern})"), F.lit(standard))
    return expr.otherwise(F.initcap(title))   # str.title() equivalent


def normalize_location(loc: Column) -> Column:
    return (
        F.when(loc == "", F.lit("Non précisé"))
         .otherwise(F.trim(F.split(loc, ",").getItem(0)))
    )


def parse_date(col: Column) -> Column:
    # Handles '2026-12-08' (LinkedIn) and '2026-12-08T10:22:00.000Z' (France-Travail).
    # try_ variant returns NULL on bad input instead of failing the job (ANSI mode).
    return F.try_to_timestamp(F.substring(col, 1, 10), F.lit("yyyy-MM-dd")).cast("date")


def extract_skills(title_raw: Column, company: Column) -> Column:
    text = F.lower(F.concat_ws(" ", title_raw, company))
    skills = F.array(*[F.lit(s) for s in SKILLS_LIST])
    found = F.filter(skills, lambda s: text.contains(s))   # higher-order function
    return F.array_join(found, ", ")


def categorize(title: Column) -> Column:
    t = F.lower(title)
    expr = F
    for category, keywords in CATEGORIES:
        hit = reduce(lambda a, b: a | b, [t.contains(k) for k in keywords])
        expr = expr.when(hit, F.lit(category))
    return expr.otherwise(F.lit("Other"))

# COMMAND ----------

def transform_bronze(df: DataFrame) -> DataFrame:
    for c in ["title", "company", "location", "date_posted", "job_url"]:
        df = df.withColumn(c, clean_text(c))

    df = (
        df.withColumn("title_raw",   F.col("title"))
          .withColumn("title",       standardize_title(F.col("title_raw")))
          .withColumn("location",    normalize_location(F.col("location")))
          .withColumn("date_posted", parse_date(F.col("date_posted")))
          .withColumn("scraped_at",  F.try_to_timestamp(F.col("scraped_at")))
          .withColumn("skills",      extract_skills(F.col("title_raw"), F.col("company")))
          .withColumn("category",    categorize(F.col("title")))
          .withColumn("processed_at", F.current_timestamp())
    )

    # Same in-batch dedup as pandas
    return df.dropDuplicates(["title", "company", "location"]).select(*SILVER_COLUMNS)

# COMMAND ----------

def bronze_to_silver(source: str) -> None:
    bronze = f"{catalog}.bronze.{source}"
    silver = f"{catalog}.silver.{source}"

    if not spark.catalog.tableExists(bronze):
        print(f"[silver] {bronze} does not exist — skipping")
        return

    df_bronze = spark.table(bronze)
    df_silver = transform_bronze(df_bronze)

    # Full snapshot each run (like if_exists="replace"), but Delta keeps history.
    (
        df_silver.write.format("delta")
        .mode("overwrite")
        .option("overwriteSchema", "true")
        .saveAsTable(silver)
    )
    print(f"[silver] {silver}: {df_bronze.count()} bronze rows → {spark.table(silver).count()} silver rows")


for source in ["linkedin", "france_travail"]:
    bronze_to_silver(source)

# COMMAND ----------

# MAGIC %md
# MAGIC ## Check the result

# COMMAND ----------

ft = spark.table(f"{catalog}.silver.france_travail")
display(ft.select("title_raw", "title", "category", "skills", "location", "date_posted").limit(20))

# COMMAND ----------

display(ft.groupBy("category").count().orderBy(F.desc("count")))
