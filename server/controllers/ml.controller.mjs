/**
 * ML Prediction Controller
 * Proxies requests from frontend to the Python ML microservice.
 */

const ML_SERVICE_URL = process.env.ML_SERVICE_URL || 'http://localhost:8001';

export const mlController = {
  async predict(req, res, next) {
    try {
      const { water_params, symptoms, survey_date, municipality, ward_no, booth_no, total_people_surveyed } = req.body;

      if (!water_params || !symptoms) {
        return res.status(400).json({
          error: 'Missing required fields: water_params and symptoms are required'
        });
      }

      // Forward to Python ML service
      const response = await fetch(`${ML_SERVICE_URL}/predict`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          water_params,
          symptoms,
          survey_date: survey_date || new Date().toISOString().split('T')[0],
          municipality,
          ward_no,
          booth_no,
          total_people_surveyed: total_people_surveyed || 0
        }),
      });

      if (!response.ok) {
        const errorBody = await response.text();
        console.error('ML service error:', response.status, errorBody);
        return res.status(response.status).json({
          error: 'ML prediction service error',
          detail: errorBody
        });
      }

      const prediction = await response.json();
      res.json(prediction);
    } catch (e) {
      // If ML service is unreachable, return a graceful fallback
      if (e.cause?.code === 'ECONNREFUSED' || e.message?.includes('fetch failed')) {
        console.warn('ML service unreachable, returning fallback response');
        return res.status(503).json({
          error: 'ML prediction service is not available',
          detail: 'The Python ML microservice is not running. Start it with: cd ml_service && python main.py',
          fallback: true
        });
      }
      next(e);
    }
  },

  async healthCheck(_req, res) {
    try {
      const response = await fetch(`${ML_SERVICE_URL}/health`, { 
        method: 'GET',
        signal: AbortSignal.timeout(3000)
      });
      const data = await response.json();
      res.json({ ml_service: data, proxy: 'ok' });
    } catch {
      res.json({ 
        ml_service: { status: 'unreachable' }, 
        proxy: 'ok',
        message: 'ML service is not running'
      });
    }
  }
};
