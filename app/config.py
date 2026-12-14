from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    neo_llm_provider: str = "gemini"
    neo_llm_model: str = ""
    gemini_api_key: str = ""
    groq_api_key: str = ""
    openrouter_api_key: str = ""
    neo_max_retries: int = 3
    neo_workspace_dir: str = "./runs"

    # Phase 3: Docker Sandbox Settings
    neo_sandbox_mode: str = "auto"  # "docker", "local", or "auto"
    neo_docker_image: str = "neo-sandbox:latest"
    neo_sandbox_timeout: int = 30
    neo_sandbox_mem_limit: str = "512m"
    neo_sandbox_cpus: float = 1.0

    # Phase 5B: Automated Live & Online Deployment
    neo_auto_deploy: bool = True
    neo_public_tunnel: bool = True
    neo_allow_host_github_fallback: bool = False
    github_token: str = ""
    github_client_id: str = ""
    github_client_secret: str = ""
    github_oauth_redirect: str = "http://127.0.0.1:8000/auth/github/callback"


settings = Settings()
