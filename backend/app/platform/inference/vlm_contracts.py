"""Pixel evidence contracts. Model observations are not calibrated ground truth."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Evidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str
    state: Literal["supported", "contradicted", "uncertain", "not_applicable"]
    evidence: str = Field(min_length=1, max_length=600)


class TransferFeature(BaseModel):
    model_config = ConfigDict(extra="forbid")
    attribute: str = Field(min_length=1, max_length=100)
    appearance: str = Field(max_length=150)
    shape: str = Field(max_length=150)
    location: str = Field(max_length=150)
    severity: str = Field(max_length=150)
    constraints: list[str] = Field(max_length=5)
    uncertainty: list[str] = Field(max_length=5)


class ReferenceEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    description: str = Field(min_length=5, max_length=1200)
    visible_subjects: list[str] = Field(max_length=12)
    visible_attributes: list[str] = Field(max_length=20)
    localized_features: list[str] = Field(max_length=12)
    camera: str = Field(max_length=400)
    lighting: str = Field(max_length=400)
    background: str = Field(max_length=400)
    uncertainty: list[str] = Field(max_length=10)
    transfer_features: list[TransferFeature] = Field(default_factory=list, max_length=5)


class VerificationEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_id: str
    requirements: list[Evidence] = Field(max_length=100)
    class_observations: list[str] = Field(max_length=30)
    exclusions: list[str] = Field(max_length=30)
    realism: str = Field(min_length=1, max_length=600)
    artifacts: list[str] = Field(max_length=20)
    composition: Literal["single_image", "collage", "uncertain"]
    safety: Literal["safe", "unsafe", "uncertain"]
    uncertainty: list[str] = Field(max_length=20)

    @model_validator(mode="before")
    @classmethod
    def keyed_requirements(cls, value):
        # Ollama's supported object grammar binds supplied IDs without predicting
        # identifiers. Persist the original list contract; never invent observations.
        if isinstance(value, dict) and isinstance(value.get("requirements"), dict):
            rows = []
            for identifier, observation in value["requirements"].items():
                if not isinstance(observation, dict) or "id" in observation:
                    raise ValueError("Keyed visual evidence requires state/evidence only")
                rows.append({"id": identifier, **observation})
            value = {**value, "requirements": rows}
        return value
