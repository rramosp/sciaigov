-- SciAIGov Initial BigQuery Schema Migration (v0.5.0)
-- All administrative/governance tables use append-only patterns paired with
-- latest-row QUALIFY ROW_NUMBER() views to avoid BigQuery DML contention.

CREATE TABLE IF NOT EXISTS `{dataset}.users` (
  user_id STRING NOT NULL,
  email STRING,
  display_name STRING NOT NULL,
  orcid STRING,
  github_user_id INT64,
  github_username STRING,
  is_platform_admin BOOL NOT NULL,
  status STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
CLUSTER BY user_id, github_user_id;

CREATE OR REPLACE VIEW `{dataset}.v_users` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY user_id ORDER BY updated_at DESC) AS rn
  FROM `{dataset}.users`
) WHERE rn = 1;

CREATE TABLE IF NOT EXISTS `{dataset}.communities` (
  community_id STRING NOT NULL,
  slug STRING NOT NULL,
  name STRING NOT NULL,
  description STRING,
  github_org STRING NOT NULL,
  github_repo_name STRING NOT NULL,
  github_repo_id INT64,
  repo_visibility STRING NOT NULL,
  branding_json STRING,
  status STRING NOT NULL,
  created_by STRING NOT NULL,
  created_at TIMESTAMP NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
CLUSTER BY community_id, slug;

CREATE OR REPLACE VIEW `{dataset}.v_communities` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (PARTITION BY community_id ORDER BY updated_at DESC) AS rn
  FROM `{dataset}.communities`
) WHERE rn = 1;

CREATE TABLE IF NOT EXISTS `{dataset}.role_assignments_events` (
  event_id STRING NOT NULL,
  user_id STRING NOT NULL,
  community_id STRING NOT NULL,
  role STRING NOT NULL,
  action STRING NOT NULL,
  granted_by STRING NOT NULL,
  reason STRING,
  effective_at TIMESTAMP NOT NULL
)
CLUSTER BY community_id, user_id;

CREATE OR REPLACE VIEW `{dataset}.v_active_role_assignments` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY community_id, user_id, role
    ORDER BY effective_at DESC, event_id DESC
  ) AS rn
  FROM `{dataset}.role_assignments_events`
) WHERE rn = 1 AND action = 'GRANT';

CREATE TABLE IF NOT EXISTS `{dataset}.policy_rules_versions` (
  policy_version_id STRING NOT NULL,
  scope STRING NOT NULL,
  community_id STRING,
  asset_kind STRING NOT NULL,
  source_maturity STRING NOT NULL,
  target_maturity STRING NOT NULL,
  rules_json STRING NOT NULL,
  updated_by STRING NOT NULL,
  effective_at TIMESTAMP NOT NULL
)
CLUSTER BY scope, community_id, asset_kind;

CREATE OR REPLACE VIEW `{dataset}.v_active_policies` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY scope, COALESCE(community_id, '__GLOBAL__'), asset_kind, source_maturity, target_maturity
    ORDER BY effective_at DESC, policy_version_id DESC
  ) AS rn
  FROM `{dataset}.policy_rules_versions`
) WHERE rn = 1;

CREATE TABLE IF NOT EXISTS `{dataset}.api_tokens` (
  token_id STRING NOT NULL,
  owner_user_id STRING NOT NULL,
  community_id STRING,
  name STRING NOT NULL,
  token_hash STRING NOT NULL,
  scopes_json STRING NOT NULL,
  expires_at TIMESTAMP,
  revoked_at TIMESTAMP,
  created_at TIMESTAMP NOT NULL
)
CLUSTER BY token_hash, community_id;

CREATE OR REPLACE VIEW `{dataset}.v_active_api_tokens` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY token_id
    ORDER BY COALESCE(revoked_at, created_at) DESC
  ) AS rn
  FROM `{dataset}.api_tokens`
) WHERE rn = 1 AND revoked_at IS NULL;

CREATE TABLE IF NOT EXISTS `{dataset}.review_attestations` (
  attestation_id STRING NOT NULL,
  pr_number INT64 NOT NULL,
  pr_url STRING,
  github_repo_id INT64,
  head_sha STRING NOT NULL,
  community_id STRING NOT NULL,
  asset_kind STRING NOT NULL,
  asset_id STRING NOT NULL,
  version STRING NOT NULL,
  source_maturity STRING NOT NULL,
  target_maturity STRING NOT NULL,
  reviewer_user_id STRING NOT NULL,
  reviewer_display_name STRING,
  reviewer_github_id INT64,
  reviewer_orcid STRING,
  source STRING NOT NULL,
  decision STRING NOT NULL,
  checklist_json STRING,
  comment STRING,
  inline_comments_json STRING,
  created_at TIMESTAMP NOT NULL
)
PARTITION BY DATE(created_at)
CLUSTER BY community_id, asset_id, pr_number;

CREATE TABLE IF NOT EXISTS `{dataset}.catalog_assets` (
  community_id STRING NOT NULL,
  community_slug STRING NOT NULL,
  kind STRING NOT NULL,
  asset_id STRING NOT NULL,
  maturity STRING NOT NULL,
  version STRING NOT NULL,
  branch_name STRING NOT NULL,
  commit_sha STRING NOT NULL,
  git_tag STRING,
  pr_number INT64,
  pr_url STRING,
  revocation_mode STRING NOT NULL,
  title STRING NOT NULL,
  summary STRING NOT NULL,
  license STRING NOT NULL,
  tags ARRAY<STRING>,
  authors_json STRING,
  dependencies_json STRING,
  manifest_json STRING,
  is_active BOOL NOT NULL,
  updated_at TIMESTAMP NOT NULL
)
CLUSTER BY community_id, kind, maturity, asset_id;

CREATE OR REPLACE VIEW `{dataset}.v_catalog_assets` AS
SELECT * EXCEPT(rn) FROM (
  SELECT *, ROW_NUMBER() OVER (
    PARTITION BY community_id, kind, asset_id, version
    ORDER BY updated_at DESC
  ) AS rn
  FROM `{dataset}.catalog_assets`
) WHERE rn = 1;

CREATE TABLE IF NOT EXISTS `{dataset}.audit_log` (
  event_id STRING NOT NULL,
  timestamp TIMESTAMP NOT NULL,
  actor_user_id STRING NOT NULL,
  actor_source STRING NOT NULL,
  action STRING NOT NULL,
  community_id STRING,
  target_ref STRING,
  details_json STRING,
  correlation_id STRING
)
PARTITION BY DATE(timestamp)
CLUSTER BY community_id, action;

CREATE TABLE IF NOT EXISTS `{dataset}.usage_telemetry` (
  timestamp TIMESTAMP NOT NULL,
  community_id STRING NOT NULL,
  kind STRING NOT NULL,
  asset_id STRING NOT NULL,
  ref_requested STRING NOT NULL,
  resolved_version STRING NOT NULL,
  client_agent STRING,
  http_status INT64 NOT NULL,
  latency_ms FLOAT64 NOT NULL
)
PARTITION BY DATE(timestamp)
CLUSTER BY community_id, kind, asset_id;

CREATE TABLE IF NOT EXISTS `{dataset}.schema_migrations` (
  migration_id STRING NOT NULL,
  checksum STRING NOT NULL,
  applied_by STRING NOT NULL,
  applied_at TIMESTAMP NOT NULL,
  description STRING
);
