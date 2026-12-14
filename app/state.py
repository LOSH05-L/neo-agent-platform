from typing import Any, Literal, TypedDict
from pydantic import BaseModel, Field

DomainType = Literal["ai_ml", "web_dev", "engineering"]


class ProjectSpec(BaseModel):
    title: str
    goal: str
    domain: DomainType = "ai_ml"
    input_modality: Literal["text", "voice", "audio", "video"] = "text"
    requirements: list[str] = Field(default_factory=list)
    verification_commands: list[str] = Field(default_factory=list)


class HealAttempt(BaseModel):
    attempt: int
    error_summary: str
    patch_summary: str
    succeeded: bool


class ExecutionResult(BaseModel):
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    passed: bool = False


class NeoState(TypedDict, total=False):
    run_id: str
    raw_prompt: str
    modality: str
    domain_hint: str
    github_token: str
    media_path: str
    spec: dict[str, Any]
    domain: DomainType
    plan: list[str]
    files: dict[str, str]
    workspace_path: str
    last_result: dict[str, Any]
    heal_history: list[dict[str, Any]]
    retry_count: int
    max_retries: int
    status: str
    pack_path: str
    deployment: dict[str, Any]
    logs: list[str]
