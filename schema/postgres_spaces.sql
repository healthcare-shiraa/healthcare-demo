-- يُنفَّذ بعد التأكد من وجود العمود patients.space_id (يضيفه init_database إن لم يوجد).
CREATE INDEX IF NOT EXISTS patients_space_idx ON patients(space_id);
CREATE OR REPLACE FUNCTION hc_patients_space_immutable() RETURNS trigger LANGUAGE plpgsql AS
$$ BEGIN IF NEW.space_id IS DISTINCT FROM OLD.space_id THEN RAISE EXCEPTION 'patients.space_id is immutable'; END IF; RETURN NEW; END $$;
CREATE OR REPLACE TRIGGER patients_space_immutable BEFORE UPDATE ON patients
FOR EACH ROW EXECUTE FUNCTION hc_patients_space_immutable();
