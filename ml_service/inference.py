"""
ArogyaJal Early Warning System - Inference Module (Adapted for Web Service)
===========================================================================
Adapted from the HuggingFace model: debjit-coder/Arogya_Jal

Handles both time-series (multiple days) and single-snapshot inference.
Uses LightGBM + XGBoost ensemble with configurable weights.
"""

import pandas as pd
import numpy as np
import pickle
import json
import warnings
import os

warnings.filterwarnings('ignore')


def engineer_features(df):
    """
    Vectorized feature engineering pipeline - no future data leakage.
    All operations are grouped by village_id to prevent cross-village contamination.

    Creates 44 strictly causal features including:
    - Missingness indicators
    - Imputed IoT features  
    - Temporal lags (t-1, t-3, t-7, t-14)
    - Rolling statistics (7-day and 14-day mean/std)
    - Derivatives (3-day rate of change)
    - Cyclical seasonal features
    - Water quality composite score
    - Interaction features
    - Cumulative burden
    """
    df = df.copy()
    df = df.sort_values(['village_id', 'timestamp']).reset_index(drop=True)

    iot_features = ['ph', 'turbidity', 'tds', 'conductivity']

    # 1. MISSINGNESS INDICATORS
    for feat in iot_features:
        df[f'{feat}_missing'] = df[feat].isna().astype(int)

    # 2. IMPUTATION (Forward-fill per village + Village Median Fallback)
    for feat in iot_features:
        df[feat] = df.groupby('village_id')[feat].transform(lambda x: x.ffill(limit=3))
        village_medians = df.groupby('village_id')[feat].transform('median')
        df[feat] = df[feat].fillna(village_medians).fillna(0)

    # 3. LAGS (t-1, t-3, t-7, t-14) - Vectorized per Village
    for feat in iot_features + ['reported_cases']:
        for lag in [1, 3, 7, 14]:
            df[f'{feat}_lag{lag}'] = df.groupby('village_id')[feat].shift(lag).fillna(0)

    # 4. ROLLING STATISTICS (7-day and 14-day)
    for window in [7, 14]:
        for feat in ['turbidity', 'reported_cases']:
            df[f'{feat}_roll_mean{window}'] = df.groupby('village_id')[feat].transform(
                lambda x: x.rolling(window=window, min_periods=1).mean()
            ).fillna(0)
            df[f'{feat}_roll_std{window}'] = df.groupby('village_id')[feat].transform(
                lambda x: x.rolling(window=window, min_periods=1).std()
            ).fillna(0)

    # 5. DERIVATIVES (3-day Rate of Change)
    for feat in ['ph', 'turbidity', 'tds', 'conductivity']:
        df[f'{feat}_roc3'] = df.groupby('village_id')[feat].transform(
            lambda x: x.diff(3)
        ).fillna(0)

    # 6. SEASONAL FEATURES (cyclical encoding of day-of-year)
    day_of_year = df['timestamp'].dt.dayofyear
    df['season_sin'] = np.sin(2 * np.pi * day_of_year / 365.25)
    df['season_cos'] = np.cos(2 * np.pi * day_of_year / 365.25)

    # 7. WATER QUALITY COMPOSITE SCORE
    # Normalize each parameter to 0-1 scale and compute weighted composite
    ph_score = 1 - np.abs(df['ph'] - 7.0) / 7.0  # Closer to 7 = better
    turb_score = 1 - np.clip(df['turbidity'] / 50, 0, 1)  # Lower = better
    tds_score = 1 - np.clip(df['tds'] / 2000, 0, 1)  # Lower = better
    df['wq_composite'] = (ph_score * 0.3 + turb_score * 0.4 + tds_score * 0.3).fillna(0)

    # 8. INTERACTION FEATURES
    df['turb_x_cases_lag1'] = df['turbidity'] * df['reported_cases_lag1']
    df['ph_deviation'] = np.abs(df['ph'] - 7.0)
    df['tds_x_turb'] = df['tds'] * df['turbidity']

    # 9. CUMULATIVE BURDEN (7-day and 14-day rolling sum of reported cases)
    for window in [7, 14]:
        df[f'cases_cumsum_{window}'] = df.groupby('village_id')['reported_cases'].transform(
            lambda x: x.rolling(window=window, min_periods=1).sum()
        ).fillna(0)

    return df


def get_ensemble_feature_columns():
    """Returns the 44 feature columns used by the ensemble model."""
    return [
        "ph_missing", "turbidity_missing", "tds_missing", "conductivity_missing",
        "ph_lag1", "ph_lag3", "ph_lag7", "ph_lag14",
        "turbidity_lag1", "turbidity_lag3", "turbidity_lag7", "turbidity_lag14",
        "tds_lag1", "tds_lag3", "tds_lag7", "tds_lag14",
        "conductivity_lag1", "conductivity_lag3", "conductivity_lag7", "conductivity_lag14",
        "reported_cases_lag1", "reported_cases_lag3", "reported_cases_lag7", "reported_cases_lag14",
        "turbidity_roll_mean7", "turbidity_roll_std7", "turbidity_roll_mean14", "turbidity_roll_std14",
        "reported_cases_roll_mean7", "reported_cases_roll_std7", "reported_cases_roll_mean14", "reported_cases_roll_std14",
        "ph_roc3", "turbidity_roc3", "tds_roc3", "conductivity_roc3",
        "season_sin", "season_cos",
        "wq_composite",
        "turb_x_cases_lag1", "ph_deviation", "tds_x_turb",
        "cases_cumsum_7", "cases_cumsum_14"
    ]


class OutbreakWarningSystem:
    """
    Production-grade ensemble early warning system for waterborne disease outbreaks.
    
    Uses weighted ensemble of LightGBM (90%) + XGBoost (10%) with configurable threshold.
    Falls back to single LightGBM model if XGBoost model is not available.
    """

    def __init__(self, model_dir='models', config_path=None):
        """
        Initialize the warning system with trained models.
        
        Parameters:
            model_dir: Directory containing model .pkl files
            config_path: Path to ensemble_config.json (optional)
        """
        self.model_dir = model_dir
        self.lgb_model = None
        self.xgb_model = None
        self.lgb_weight = 0.9
        self.xgb_weight = 0.1
        self.threshold = 0.3774
        self.feature_cols = get_ensemble_feature_columns()

        # Load config
        if config_path and os.path.exists(config_path):
            with open(config_path, 'r') as f:
                config = json.load(f)
                self.lgb_weight = config.get('lgb_weight', 0.9)
                self.xgb_weight = config.get('xgb_weight', 0.1)
                self.threshold = config.get('threshold', 0.3774)
                if 'feature_columns' in config:
                    self.feature_cols = config['feature_columns']

        # Load LightGBM model
        lgb_path = os.path.join(model_dir, 'model_lgbm_v2.pkl')
        if os.path.exists(lgb_path):
            with open(lgb_path, 'rb') as f:
                self.lgb_model = pickle.load(f)
            print(f"[OK] LightGBM model loaded from {lgb_path}")
        else:
            print(f"[WARN] LightGBM model not found at {lgb_path}")

        # Load XGBoost model
        xgb_path = os.path.join(model_dir, 'model_xgb_v2.pkl')
        if os.path.exists(xgb_path):
            with open(xgb_path, 'rb') as f:
                self.xgb_model = pickle.load(f)
            print(f"[OK] XGBoost model loaded from {xgb_path}")
        else:
            print(f"[WARN] XGBoost model not found at {xgb_path} - using LightGBM only")

    def predict(self, df):
        """
        Generate outbreak predictions using ensemble of LightGBM + XGBoost.
        
        Parameters:
            df: DataFrame with columns: timestamp, village_id, ph, turbidity,
                tds, conductivity, reported_cases
        
        Returns:
            dict with probabilities, predictions, risk_levels, and dataframe
        """
        if self.lgb_model is None:
            raise ValueError("No models loaded. Please check model files.")

        # Engineer features
        df_fe = engineer_features(df)

        # Ensure all feature columns exist, fill missing with 0
        for col in self.feature_cols:
            if col not in df_fe.columns:
                df_fe[col] = 0

        X = df_fe[self.feature_cols].values

        # Ensemble prediction
        lgb_proba = self.lgb_model.predict_proba(X)[:, 1]

        if self.xgb_model is not None:
            xgb_proba = self.xgb_model.predict_proba(X)[:, 1]
            probabilities = self.lgb_weight * lgb_proba + self.xgb_weight * xgb_proba
        else:
            probabilities = lgb_proba

        predictions = (probabilities >= self.threshold).astype(int)

        # Classify risk levels
        risk_levels = []
        for p in probabilities:
            if p >= 0.7:
                risk_levels.append('Critical')
            elif p >= 0.5:
                risk_levels.append('High')
            elif p >= 0.3:
                risk_levels.append('Medium')
            else:
                risk_levels.append('Low')

        df_fe['outbreak_probability'] = probabilities
        df_fe['outbreak_alert'] = predictions
        df_fe['risk_level'] = risk_levels

        return {
            'probabilities': probabilities.tolist(),
            'predictions': predictions.tolist(),
            'risk_levels': risk_levels,
            'dataframe': df_fe
        }

    def predict_single_snapshot(self, water_params, symptoms, survey_date=None):
        """
        Predict outbreak risk from a single survey snapshot.
        
        For single-snapshot inference, lags default to 0 (no history),
        which the model handles gracefully.

        Parameters:
            water_params: list of dicts with keys: ph, turbidity, tds, conductivity
            symptoms: dict with keys: diarrhoea, abdominalPain, vomiting, fever, etc.
            survey_date: date string (YYYY-MM-DD), defaults to today
        
        Returns:
            dict with outbreak_probability, risk_level, is_outbreak, details
        """
        if survey_date is None:
            survey_date = pd.Timestamp.now().strftime('%Y-%m-%d')

        # Derive reported_cases from symptom counts
        reported_cases = sum([
            symptoms.get('diarrhoea', 0),
            symptoms.get('abdominalPain', 0),
            symptoms.get('vomiting', 0),
        ])

        # Average water params across all water bodies
        if water_params and len(water_params) > 0:
            avg_ph = np.mean([float(w.get('ph', 7.0)) for w in water_params])
            avg_turbidity = np.mean([float(w.get('turbidity', 1.0)) for w in water_params])
            avg_tds = np.mean([float(w.get('tds', 300)) for w in water_params])
            avg_conductivity = np.mean([float(w.get('conductivity', 450)) for w in water_params])
        else:
            avg_ph, avg_turbidity, avg_tds, avg_conductivity = 7.0, 1.0, 300, 450

        # Build a minimal time-series DataFrame (single row)
        df = pd.DataFrame({
            'timestamp': pd.to_datetime([survey_date]),
            'village_id': ['SURVEY_LOCATION'],
            'ph': [avg_ph],
            'turbidity': [avg_turbidity],
            'tds': [avg_tds],
            'conductivity': [avg_conductivity],
            'reported_cases': [reported_cases]
        })

        result = self.predict(df)

        # Get the last (most recent) prediction
        prob = float(result['probabilities'][-1])
        risk = result['risk_levels'][-1]
        is_outbreak = bool(result['predictions'][-1])

        # Generate contributing factors analysis
        contributing_factors = self._analyze_factors(
            avg_ph, avg_turbidity, avg_tds, avg_conductivity, reported_cases
        )

        # Generate recommended actions based on risk
        actions = self._get_recommended_actions(risk, avg_ph, avg_turbidity, avg_tds, reported_cases)

        return {
            'outbreak_probability': round(prob * 100, 2),  # As percentage
            'risk_level': risk,
            'is_outbreak': is_outbreak,
            'threshold_used': self.threshold,
            'model_version': '2.0',
            'ensemble_weights': {
                'lightgbm': self.lgb_weight,
                'xgboost': self.xgb_weight
            },
            'input_summary': {
                'avg_ph': round(avg_ph, 2),
                'avg_turbidity': round(avg_turbidity, 2),
                'avg_tds': round(avg_tds, 2),
                'avg_conductivity': round(avg_conductivity, 2),
                'reported_cases': reported_cases
            },
            'contributing_factors': contributing_factors,
            'recommended_actions': actions,
            'forecast_statement': self._generate_forecast(prob, risk, reported_cases)
        }

    def _analyze_factors(self, ph, turbidity, tds, conductivity, cases):
        """Analyze which factors are contributing most to outbreak risk."""
        factors = []

        # pH analysis
        ph_dev = abs(ph - 7.0)
        if ph_dev > 1.5:
            factors.append({
                'factor': 'pH Level',
                'value': round(ph, 2),
                'severity': 'high',
                'detail': f'pH {ph:.2f} deviates significantly from neutral (7.0). '
                         f'{"Highly acidic" if ph < 5.5 else "Highly alkaline" if ph > 8.5 else "Moderate deviation"}.'
            })
        elif ph_dev > 0.5:
            factors.append({
                'factor': 'pH Level',
                'value': round(ph, 2),
                'severity': 'medium',
                'detail': f'pH {ph:.2f} shows moderate deviation from safe range (6.5-8.5).'
            })

        # Turbidity analysis
        if turbidity > 10:
            factors.append({
                'factor': 'Water Turbidity',
                'value': round(turbidity, 2),
                'severity': 'high',
                'detail': f'Turbidity {turbidity:.2f} NTU exceeds hazardous threshold (>10 NTU). '
                         f'Indicates heavy particulate contamination.'
            })
        elif turbidity > 5:
            factors.append({
                'factor': 'Water Turbidity',
                'value': round(turbidity, 2),
                'severity': 'medium',
                'detail': f'Turbidity {turbidity:.2f} NTU is above acceptable limit (>5 NTU).'
            })

        # TDS analysis
        if tds > 600:
            factors.append({
                'factor': 'Total Dissolved Solids',
                'value': round(tds, 2),
                'severity': 'high',
                'detail': f'TDS {tds:.0f} ppm exceeds safe drinking water standards (>600 ppm).'
            })
        elif tds > 300:
            factors.append({
                'factor': 'Total Dissolved Solids',
                'value': round(tds, 2),
                'severity': 'medium',
                'detail': f'TDS {tds:.0f} ppm is above ideal range (>300 ppm).'
            })

        # Reported cases analysis
        if cases >= 5:
            factors.append({
                'factor': 'Reported Disease Cases',
                'value': cases,
                'severity': 'high',
                'detail': f'{cases} symptomatic cases reported. Strong epidemiological signal.'
            })
        elif cases >= 2:
            factors.append({
                'factor': 'Reported Disease Cases',
                'value': cases,
                'severity': 'medium',
                'detail': f'{cases} symptomatic cases reported. Moderate epidemiological signal.'
            })

        # Sort by severity
        severity_order = {'high': 0, 'medium': 1, 'low': 2}
        factors.sort(key=lambda x: severity_order.get(x['severity'], 3))

        return factors

    def _get_recommended_actions(self, risk, ph, turbidity, tds, cases):
        """Generate recommended actions based on risk level and parameters."""
        actions = []

        if risk == 'Critical':
            actions.extend([
                'IMMEDIATE: Issue public boil-water advisory for affected areas',
                'IMMEDIATE: Deploy emergency water purification units',
                'Deploy rapid disease response team within 24 hours',
                'Suspend consumption from contaminated water sources',
                'Activate emergency chlorination of water supply',
                'Notify state-level health authorities for epidemic preparedness',
                'Set up medical camps in affected wards for symptomatic treatment'
            ])
        elif risk == 'High':
            actions.extend([
                'Issue precautionary boil-water advisory for affected wards',
                'Increase water testing frequency to daily monitoring',
                'Deploy chlorine tablets and water purification sachets',
                'Conduct community awareness campaigns on water hygiene',
                'Alert local healthcare facilities for potential case surge',
                'Inspect water supply pipelines for contamination sources'
            ])
        elif risk == 'Medium':
            actions.extend([
                'Increase water quality monitoring frequency',
                'Distribute educational materials on safe water practices',
                'Verify chlorine residual levels at distribution points',
                'Monitor disease reporting trends over next 7 days',
                'Conduct routine sanitary inspection of water sources'
            ])
        else:
            actions.extend([
                'Continue routine water quality monitoring',
                'Maintain standard chlorination protocols',
                'Review epidemiological data in next scheduled assessment'
            ])

        # Add specific actions based on parameters
        if turbidity > 10:
            actions.append('SPECIFIC: Water source filtration/sedimentation required for turbidity reduction')
        if ph < 6.0 or ph > 9.0:
            actions.append(f'SPECIFIC: pH correction needed (current: {ph:.2f}, target: 6.5-8.5)')
        if tds > 600:
            actions.append('SPECIFIC: Install reverse osmosis or TDS reduction system')

        return actions

    def _generate_forecast(self, probability, risk, cases):
        """Generate a human-readable forecast statement."""
        pct = probability * 100
        
        if risk == 'Critical':
            return (
                f"CRITICAL ALERT: Based on current water quality indicators and epidemiological data, "
                f"there is a {pct:.1f}% probability of a waterborne disease outbreak (≥3 cases) "
                f"within the next 7 days. Immediate public health intervention is strongly recommended. "
                f"Currently {cases} symptomatic cases have been reported."
            )
        elif risk == 'High':
            return (
                f"HIGH RISK: Analysis indicates a {pct:.1f}% probability of outbreak conditions "
                f"developing within 7 days. Water quality parameters show deterioration. "
                f"Preventive measures and enhanced monitoring should be initiated immediately."
            )
        elif risk == 'Medium':
            return (
                f"MODERATE RISK: There is a {pct:.1f}% probability of outbreak conditions. "
                f"Water quality indicators suggest emerging contamination patterns. "
                f"Increased vigilance and proactive testing is recommended."
            )
        else:
            return (
                f"LOW RISK: Current analysis shows a {pct:.1f}% outbreak probability. "
                f"Water quality parameters are within acceptable limits. "
                f"Routine monitoring should continue as scheduled."
            )
