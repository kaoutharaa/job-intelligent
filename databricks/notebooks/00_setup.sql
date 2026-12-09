-- Databricks notebook source
-- MAGIC %md
-- MAGIC # 00 — Setup (Unity Catalog)
-- MAGIC Creates the Medallion schemas and the volume that receives raw scraped files.
-- MAGIC
-- MAGIC ```
-- MAGIC workspace (catalog)
-- MAGIC ├── bronze  → linkedin, france_travail   + volume raw_files
-- MAGIC ├── silver  → linkedin, france_travail
-- MAGIC └── gold    → jobs
-- MAGIC ```

-- COMMAND ----------

CREATE SCHEMA IF NOT EXISTS workspace.bronze;
CREATE SCHEMA IF NOT EXISTS workspace.silver;
CREATE SCHEMA IF NOT EXISTS workspace.gold;
CREATE VOLUME IF NOT EXISTS workspace.bronze.raw_files;
