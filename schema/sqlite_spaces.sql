-- يُنفَّذ بعد التأكد من وجود العمود patients.space_id (يضيفه init_database إن لم يوجد).
CREATE INDEX IF NOT EXISTS patients_space_idx ON patients(space_id);
CREATE TRIGGER IF NOT EXISTS patients_space_immutable BEFORE UPDATE OF space_id ON patients
WHEN NEW.space_id IS NOT OLD.space_id
BEGIN SELECT RAISE(ABORT, 'patients.space_id is immutable'); END;
