from prometheus_client import Counter, Gauge, Histogram

API_REQUESTS = Counter(
    "clipsense_api_requests_total",
    "Total API requests",
    ["method", "path", "status"],
)
API_LATENCY = Histogram(
    "clipsense_api_request_duration_seconds",
    "API request latency in seconds",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0),
)
QUEUE_DEPTH = Gauge("clipsense_queue_depth", "Number of jobs waiting in queued state")
OLDEST_JOB_AGE = Gauge("clipsense_oldest_queued_job_seconds", "Age of oldest queued job in seconds")
ACTIVE_JOBS = Gauge("clipsense_active_jobs", "Number of currently leased/running jobs")
JOB_OUTCOMES = Counter(
    "clipsense_job_outcomes_total", "Job outcomes", ["outcome", "worker_mode"]
)
STAGE_DURATION = Histogram(
    "clipsense_stage_duration_seconds",
    "Processing stage duration in seconds",
    ["stage", "worker_mode"],
    buckets=(0.1, 0.5, 1.0, 5.0, 15.0, 30.0, 60.0, 120.0, 300.0),
)
MODEL_LOAD_TIME = Gauge("clipsense_model_load_seconds", "Worker model loading time in seconds")
MEDIA_PROCESSED_SECONDS = Counter(
    "clipsense_media_processed_seconds_total",
    "Seconds of media processed",
    ["worker_mode"],
)
COMPUTE_SECONDS = Counter(
    "clipsense_compute_seconds_total",
    "Seconds of worker compute spent processing",
    ["worker_mode"],
)
GPU_AVAILABLE = Gauge("clipsense_gpu_available", "1 if a GPU worker is available, else 0")
GPU_UTILIZATION = Gauge("clipsense_gpu_utilization_percent", "GPU utilization percent")
GPU_MEMORY_USED_MB = Gauge("clipsense_gpu_memory_used_mb", "GPU memory used in MiB")
WORKER_DRAINING = Gauge("clipsense_worker_draining", "1 if worker is draining, else 0")
