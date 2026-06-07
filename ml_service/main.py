"""
ArogyaJal ML Prediction Service - FastAPI Application
=====================================================
Serves waterborne disease outbreak predictions via REST API.
Downloads model artifacts from HuggingFace on startup.
"""

import os
import sys
import requests
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from typing import List, Optional
from datetime import datetime

# Add current directory to path
sys.path.insert(0, os.path.dirname(__file__))

from inference import OutbreakWarningSystem

# ============================================================
# Configuration
# ============================================================
MODEL_DIR = os.path.join(os.path.dirname(__file__), 'models')
CONFIG_PATH = os.path.join(MODEL_DIR, 'ensemble_config.json')
HF_BASE_URL = "https://huggingface.co/debjit-coder/Arogya_Jal/resolve/main"

MODEL_FILES = [
    'model_lgbm_v2.pkl',
    'model_xgb_v2.pkl',
    'ensemble_config.json',
]

# ============================================================
# Model Download
# ============================================================

def download_models():
    """Download model files from HuggingFace if not already present."""
    os.makedirs(MODEL_DIR, exist_ok=True)

    for filename in MODEL_FILES:
        filepath = os.path.join(MODEL_DIR, filename)
        if os.path.exists(filepath):
            print(f"  [OK] {filename} already exists")
            continue

        url = f"{HF_BASE_URL}/{filename}"
        print(f"  [DOWNLOADING] {filename} from {url}...")
        try:
            resp = requests.get(url, stream=True, timeout=120)
            resp.raise_for_status()
            with open(filepath, 'wb') as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    f.write(chunk)
            print(f"  [DONE] {filename} downloaded ({os.path.getsize(filepath)} bytes)")
        except Exception as e:
            print(f"  [FAIL] Failed to download {filename}: {e}")
            if filename == 'model_lgbm_v2.pkl':
                print("  FATAL: Primary model file required. Service cannot start.")
                raise

# ============================================================
# Pydantic Models (Request/Response Schemas)
# ============================================================

class WaterBodyParam(BaseModel):
    wid: Optional[int] = None
    ph: float = Field(default=7.0, ge=0, le=14)
    turbidity: float = Field(default=1.0, ge=0)
    tds: float = Field(default=300, ge=0)
    conductivity: float = Field(default=450, ge=0)

class SymptomsData(BaseModel):
    diarrhoea: int = 0
    abdominalPain: int = 0
    dehydrationWeakness: int = 0
    vomiting: int = 0
    fever: int = 0
    skinRashes: int = 0

class PredictionRequest(BaseModel):
    water_params: List[WaterBodyParam]
    symptoms: SymptomsData
    survey_date: Optional[str] = None
    municipality: Optional[str] = None
    ward_no: Optional[str] = None
    booth_no: Optional[str] = None
    total_people_surveyed: Optional[int] = 0

class ContributingFactor(BaseModel):
    factor: str
    value: float
    severity: str
    detail: str

class PredictionResponse(BaseModel):
    outbreak_probability: float
    risk_level: str
    is_outbreak: bool
    threshold_used: float
    model_version: str
    ensemble_weights: dict
    input_summary: dict
    contributing_factors: List[ContributingFactor]
    recommended_actions: List[str]
    forecast_statement: str
    timestamp: str

# ============================================================
# FastAPI Application
# ============================================================

app = FastAPI(
    title="ArogyaJal ML Prediction Service",
    description="Waterborne disease outbreak prediction using LightGBM + XGBoost ensemble",
    version="2.0.0"
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Global model instance
warning_system: Optional[OutbreakWarningSystem] = None


@app.on_event("startup")
async def startup_event():
    """Download models and initialize the warning system on startup."""
    global warning_system
    print("=" * 60)
    print("ArogyaJal ML Service - Starting Up")
    print("=" * 60)

    print("\n[*] Checking model files...")
    download_models()

    print("\n[*] Initializing OutbreakWarningSystem...")
    try:
        warning_system = OutbreakWarningSystem(
            model_dir=MODEL_DIR,
            config_path=CONFIG_PATH
        )
        print("\n[READY] ML Service ready for predictions!")
    except Exception as e:
        print(f"\n[ERROR] Failed to initialize warning system: {e}")
        warning_system = None

    print("=" * 60)


@app.get("/health")
async def health_check():
    """Health check endpoint."""
    return {
        "status": "ok" if warning_system is not None else "degraded",
        "service": "arogyajal-ml",
        "version": "2.0.0",
        "models_loaded": warning_system is not None
    }


@app.post("/predict", response_model=PredictionResponse)
async def predict_outbreak(request: PredictionRequest):
    """
    Predict waterborne disease outbreak risk from survey data.
    
    Takes water quality parameters and symptom data from a survey,
    runs them through the LightGBM + XGBoost ensemble model,
    and returns outbreak probability with risk analysis.
    """
    if warning_system is None:
        raise HTTPException(
            status_code=503,
            detail="ML models not loaded. Service is starting up or model download failed."
        )

    try:
        # Convert Pydantic models to dicts
        water_params = [wp.model_dump() for wp in request.water_params]
        symptoms = request.symptoms.model_dump()

        # Run prediction
        result = warning_system.predict_single_snapshot(
            water_params=water_params,
            symptoms=symptoms,
            survey_date=request.survey_date
        )

        # Add timestamp
        result['timestamp'] = datetime.now().isoformat()

        return PredictionResponse(**result)

    except Exception as e:
        raise HTTPException(
            status_code=500,
            detail=f"Prediction failed: {str(e)}"
        )


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("ML_SERVICE_PORT", 8001))
    uvicorn.run(app, host="0.0.0.0", port=port)
