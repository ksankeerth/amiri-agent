# The Cloud Run services and the tick.

locals {
  # the agents: private (the server calls them with an ID token); one instance each, as their run
  # stores are local files. cpu_idle = false where a run continues in the background after the 202.
  agents = {
    investigation = { cpu_idle = false, env = { DATA_AUTH = "id_token" } }
    monitor       = { cpu_idle = false, env = {} }
    setup         = { cpu_idle = true, env = { SERVER_AUTH = "id_token" } }
    # BigQuery jobs run in (and are billed to) this project; GDELT's tables are public
    radar = { cpu_idle = false, env = { BQ_PROJECT = var.project_id } }
  }
  # logs: one JSON line per entry, linked to its trace; no line per request (Cloud Run's request log has those)
  log_env = {
    LOG_FORMAT = "json"
    LOG_LEVEL  = var.log_level
  }
  agent_env = merge(local.log_env, {
    GOOGLE_GENAI_USE_ENTERPRISE = "true"
    GOOGLE_GENAI_USE_VERTEXAI   = "true"
    GOOGLE_CLOUD_PROJECT        = var.project_id
    GOOGLE_CLOUD_LOCATION       = "global"
    # traces keep timings, model and tool calls, but never a prompt, an answer or what a person typed
    ADK_CAPTURE_MESSAGE_CONTENT_IN_SPANS               = "false"
    OTEL_INSTRUMENTATION_GENAI_CAPTURE_MESSAGE_CONTENT = "false"
  })

  server_env = merge(local.log_env, {
    GOOGLE_CLOUD_PROJECT  = var.project_id # links log lines to their request's trace
    INSTITUTION_ID        = var.institution_id
    SERVER_PUBLIC_URL     = local.server_url
    AUTH_MODE             = var.auth_mode
    RECAPTCHA_SITE_KEY    = var.recaptcha_site_key
    RECAPTCHA_HOSTNAMES   = local.server_hostname
    AUTH_LOCAL_AGENTS     = "false"
    PROTOTYPE_RESET       = tostring(var.prototype_reset)
    DEMO_LOCK             = tostring(var.demo_lock)
    METRICS_VALIDATION    = var.metrics_validation ? "on" : "off"
    INTERNAL_AUTH         = "id_token"
    INTERNAL_CALLERS      = join(",", local.internal_callers)
    INVESTIGATION_URL     = google_cloud_run_v2_service.agent["investigation"].uri
    INVESTIGATION_AUTH    = "id_token"
    MONITOR_URL           = google_cloud_run_v2_service.agent["monitor"].uri
    MONITOR_AUTH          = "id_token"
    ASSISTANT_BACKEND     = "http"
    ASSISTANT_URL         = google_cloud_run_v2_service.agent["setup"].uri
    ASSISTANT_AUTH        = "id_token"
    RADAR_URL             = var.radar_url != "" ? var.radar_url : google_cloud_run_v2_service.agent["radar"].uri
    RADAR_AUTH            = "id_token"
    RADAR_DAILY_BYTES_CAP = tostring(var.radar_daily_bytes_cap)
    RADAR_EVERY_MINUTES   = tostring(var.radar_every_minutes)
    RADAR_RUN_AT          = var.radar_run_at
    RADAR_RUN_NOW_PER_DAY = tostring(var.radar_run_now_per_day)
    DB_POOL_MAX           = "5" # db-f1-micro allows about 25 connections in all
  }, var.server_env)

  sql_volume = google_sql_database_instance.db.connection_name
}

resource "google_cloud_run_v2_service" "agent" {
  for_each            = local.agents
  name                = "amiri-${each.key}"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL" # reachable, but only callers with run.invoker get in
  deletion_protection = false

  template {
    service_account = google_service_account.sa[each.key].email
    timeout         = "300s"
    scaling {
      min_instance_count = 0
      max_instance_count = 1
    }
    containers {
      image = local.images[each.key]
      ports {
        container_port = 8080
      }
      resources {
        limits            = { cpu = "1", memory = "1Gi" }
        cpu_idle          = each.value.cpu_idle
        startup_cpu_boost = true
      }
      dynamic "env" {
        for_each = merge(local.agent_env, each.value.env)
        content {
          name  = env.key
          value = env.value
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.image_tag != ""
      error_message = "No image_tag yet: run infra/scripts/build.sh first (it writes image.auto.tfvars)."
    }
  }

  depends_on = [google_project_iam_member.grants]
}

resource "google_cloud_run_v2_service_iam_member" "server_calls_agents" {
  for_each = google_cloud_run_v2_service.agent
  name     = each.value.name
  location = each.value.location
  role     = "roles/run.invoker"
  member   = "serviceAccount:${google_service_account.sa["server"].email}"
}

resource "google_cloud_run_v2_service" "server" {
  name                = local.server_name
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.sa["server"].email
    timeout         = "600s" # a setup-agent turn takes up to 120 s; the tick waits on the agents' answers
    scaling {
      min_instance_count = var.server_min_instances
      max_instance_count = var.server_max_instances
    }
    volumes {
      name = "cloudsql"
      cloud_sql_instance {
        instances = [local.sql_volume]
      }
    }
    containers {
      image = local.images["server"]
      ports {
        container_port = 8080
      }
      resources {
        limits            = { cpu = "1", memory = "512Mi" }
        cpu_idle          = true
        startup_cpu_boost = true
      }
      volume_mounts {
        name       = "cloudsql"
        mount_path = "/cloudsql"
      }
      dynamic "env" {
        for_each = local.server_env
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = google_secret_manager_secret.s
        content {
          name = env.key
          value_source {
            secret_key_ref {
              secret  = env.value.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.image_tag != ""
      error_message = "No image_tag yet: run infra/scripts/build.sh first (it writes image.auto.tfvars)."
    }
  }

  depends_on = [google_secret_manager_secret_iam_member.server_reads, google_project_iam_member.grants]
}

# the web app is public; the bot check (AUTH_MODE=prototype: a reCAPTCHA box, no login) guards everything behind it
resource "google_cloud_run_v2_service_iam_member" "public" {
  name     = google_cloud_run_v2_service.server.name
  location = google_cloud_run_v2_service.server.location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ------------------------------------------------------------------ the live sample API (optional)

# The sample bank and insurer served as a Metrics Spec API (`amiri sample-api`), so "Your bank's API" on Data
# connections can be shown end to end. The server's own image with another command; no database; made-up figures,
# so it is public. With sample_api_key_enabled it asks for a key (SAMPLE_API_KEY), to show key authorization.
resource "google_secret_manager_secret" "sample_api_key" {
  count     = var.sample_api_enabled && var.sample_api_key_enabled ? 1 : 0
  secret_id = "SAMPLE_API_KEY"
  labels    = { app = "amiri-agent" }
  annotations = {
    purpose = "the key the live sample API asks for (infra/scripts/secrets.sh SAMPLE_API_KEY)"
  }
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "sample_api_reads" {
  count     = length(google_secret_manager_secret.sample_api_key)
  secret_id = google_secret_manager_secret.sample_api_key[0].id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.sa["sample_api"].email}"
}

resource "google_cloud_run_v2_service" "sample_api" {
  count               = var.sample_api_enabled ? 1 : 0
  name                = "amiri-sample-api"
  location            = var.region
  ingress             = "INGRESS_TRAFFIC_ALL"
  deletion_protection = false

  template {
    service_account = google_service_account.sa["sample_api"].email
    timeout         = "300s"
    scaling {
      min_instance_count = 0
      max_instance_count = 2
    }
    containers {
      image = local.images["server"]
      # the image has no ENTRYPOINT (its CMD starts the server): this command replaces it. PORT is Cloud Run's 8080.
      command = ["amiri"]
      args    = ["sample-api", "--host", "0.0.0.0", "--port", "8080"]
      ports {
        container_port = 8080
      }
      resources {
        limits            = { cpu = "1", memory = "1Gi" } # a sample is generated in memory
        cpu_idle          = true
        startup_cpu_boost = true
      }
      dynamic "env" {
        for_each = merge(local.log_env, {
          SAMPLE_API_SCENARIO = var.sample_api_scenario
          SAMPLE_API_PROFILE  = var.sample_api_profile == "" ? "" : "/srv/profiles/${var.sample_api_profile}.json"
        })
        content {
          name  = env.key
          value = env.value
        }
      }
      dynamic "env" {
        for_each = google_secret_manager_secret.sample_api_key
        content {
          name = "SAMPLE_API_KEY"
          value_source {
            secret_key_ref {
              secret  = env.value.secret_id
              version = "latest"
            }
          }
        }
      }
    }
  }

  lifecycle {
    precondition {
      condition     = var.image_tag != ""
      error_message = "No image_tag yet: run infra/scripts/build.sh first (it writes image.auto.tfvars)."
    }
  }

  depends_on = [google_project_iam_member.grants, google_secret_manager_secret_iam_member.sample_api_reads]
}

# public: it serves made-up figures (with a key, if sample_api_key_enabled)
resource "google_cloud_run_v2_service_iam_member" "sample_api_public" {
  count    = length(google_cloud_run_v2_service.sample_api)
  name     = google_cloud_run_v2_service.sample_api[0].name
  location = google_cloud_run_v2_service.sample_api[0].location
  role     = "roles/run.invoker"
  member   = "allUsers"
}

# ------------------------------------------------------------------ the tick

resource "google_cloud_scheduler_job" "tick" {
  name             = "amiri-tick"
  region           = var.region
  description      = "The work tick: market series, monitors, Radar, investigations, alerts"
  schedule         = "*/15 * * * *"
  time_zone        = "Etc/UTC"
  attempt_deadline = "600s"
  paused           = !var.awake # the switch: no ticks while the database is stopped

  retry_config {
    retry_count = 0 # the next tick picks up what this one missed
  }

  http_target {
    http_method = "POST"
    uri         = "${local.server_url}/internal/tick"
    oidc_token {
      service_account_email = google_service_account.sa["scheduler"].email
      audience              = local.server_url
    }
  }

  depends_on = [google_project_service.apis, google_cloud_run_v2_service.server]
}
