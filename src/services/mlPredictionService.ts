/**
 * ML Prediction Service
 * Calls the backend ML prediction API for waterborne disease outbreak analysis.
 */

import { supabase } from '@/lib/supabase';

// ============================================================
// Types
// ============================================================

export interface WaterBodyMLInput {
  wid?: number;
  ph: number;
  turbidity: number;
  tds: number;
  conductivity: number;
}

export interface SymptomsMLInput {
  diarrhoea: number;
  abdominalPain: number;
  dehydrationWeakness: number;
  vomiting: number;
  fever: number;
  skinRashes: number;
}

export interface ContributingFactor {
  factor: string;
  value: number;
  severity: 'high' | 'medium' | 'low';
  detail: string;
}

export interface MLPredictionResult {
  outbreak_probability: number; // 0-100 percentage
  risk_level: 'Low' | 'Medium' | 'High' | 'Critical';
  is_outbreak: boolean;
  threshold_used: number;
  model_version: string;
  ensemble_weights: {
    lightgbm: number;
    xgboost: number;
  };
  input_summary: {
    avg_ph: number;
    avg_turbidity: number;
    avg_tds: number;
    avg_conductivity: number;
    reported_cases: number;
  };
  contributing_factors: ContributingFactor[];
  recommended_actions: string[];
  forecast_statement: string;
  timestamp: string;
}

export interface MLPredictionError {
  error: string;
  detail?: string;
  fallback?: boolean;
}

// ============================================================
// API Configuration
// ============================================================

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8788';

// ============================================================
// Prediction Function
// ============================================================

/**
 * Send survey data to the ML model for outbreak prediction.
 * 
 * @param waterParams - Array of water body measurements
 * @param symptoms - Symptom counts from the survey
 * @param surveyDate - Date of the survey (YYYY-MM-DD)
 * @param metadata - Optional metadata (municipality, ward, booth)
 * @returns ML prediction result or throws on error
 */
export async function predictOutbreak(
  waterParams: WaterBodyMLInput[],
  symptoms: SymptomsMLInput,
  surveyDate?: string,
  metadata?: {
    municipality?: string;
    ward_no?: string;
    booth_no?: string;
    total_people_surveyed?: number;
  }
): Promise<MLPredictionResult> {
  // Get the auth token for authenticated API calls
  const { data: { session } } = await supabase.auth.getSession();
  const token = session?.access_token;

  if (!token) {
    throw new Error('Authentication required. Please log in again.');
  }

  const requestBody = {
    water_params: waterParams.map(wp => ({
      wid: wp.wid || 0,
      ph: wp.ph,
      turbidity: wp.turbidity,
      tds: wp.tds,
      conductivity: wp.conductivity,
    })),
    symptoms: {
      diarrhoea: symptoms.diarrhoea || 0,
      abdominalPain: symptoms.abdominalPain || 0,
      dehydrationWeakness: symptoms.dehydrationWeakness || 0,
      vomiting: symptoms.vomiting || 0,
      fever: symptoms.fever || 0,
      skinRashes: symptoms.skinRashes || 0,
    },
    survey_date: surveyDate || new Date().toISOString().split('T')[0],
    ...metadata,
  };

  const response = await fetch(`${API_BASE}/api/ml/predict`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'Authorization': `Bearer ${token}`,
    },
    body: JSON.stringify(requestBody),
  });

  if (!response.ok) {
    const errorData: MLPredictionError = await response.json().catch(() => ({
      error: `HTTP ${response.status}: ${response.statusText}`,
    }));

    if (errorData.fallback || response.status === 503) {
      throw new MLServiceUnavailableError(
        errorData.detail || 'ML prediction service is not available'
      );
    }

    throw new Error(errorData.detail || errorData.error || 'Prediction failed');
  }

  return response.json();
}

// ============================================================
// Custom Error Class
// ============================================================

export class MLServiceUnavailableError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'MLServiceUnavailableError';
  }
}

// ============================================================
// Utility Functions
// ============================================================

/**
 * Get the color class for a risk level badge.
 */
export function getRiskLevelColor(risk: string): string {
  switch (risk) {
    case 'Critical':
      return 'bg-red-600 text-white';
    case 'High':
      return 'bg-orange-500 text-white';
    case 'Medium':
      return 'bg-amber-500 text-white';
    case 'Low':
      return 'bg-emerald-500 text-white';
    default:
      return 'bg-slate-500 text-white';
  }
}

/**
 * Get the color for the probability gauge.
 */
export function getProbabilityColor(probability: number): string {
  if (probability >= 70) return '#dc2626'; // red-600
  if (probability >= 50) return '#f97316'; // orange-500
  if (probability >= 30) return '#f59e0b'; // amber-500
  return '#10b981'; // emerald-500
}

/**
 * Get severity badge color for contributing factors.
 */
export function getSeverityColor(severity: string): string {
  switch (severity) {
    case 'high':
      return 'bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-400';
    case 'medium':
      return 'bg-amber-100 text-amber-800 dark:bg-amber-950 dark:text-amber-400';
    case 'low':
      return 'bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-400';
    default:
      return 'bg-slate-100 text-slate-800';
  }
}
