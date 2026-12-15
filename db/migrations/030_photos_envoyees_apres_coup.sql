-- Photo du tableau de bord envoyée après coup : read_at = moment retrouvé par le GPS, sent_at = envoi.
ALTER TABLE dashboard_readings ADD COLUMN IF NOT EXISTS sent_at timestamptz;
