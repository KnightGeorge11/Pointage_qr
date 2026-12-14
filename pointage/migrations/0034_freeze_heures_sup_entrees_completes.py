from django.db import migrations


TRIGGER_NAME = "pointage_freeze_heures_supplementaires"
FUNCTION_NAME = "pointage_freeze_heures_supplementaires_fn"

# Le gel installé en 0014 ne regardait que le départ, la date, le site et la
# période. Or les heures sup dépendent aussi de l'heure d'arrivée (jour férié :
# toute la durée compte), de la date de départ (garde sur deux jours) et du
# type de journée. Corriger l'arrivée d'un pointage de jour férié laissait donc
# l'ancien montant figé.
#
# Deuxième changement : un recalcul explicite reste possible. La commande
# ``recalculer_heures_supplementaires`` pose, dans sa transaction,
# ``SET LOCAL pointage.recalcul_heures_sup = 'on'`` ; le gel est alors levé
# pour cette seule transaction, et chaque changement est tracé dans
# PointageAudit. Sans ce réglage, le comportement historique est inchangé.
FORWARD_SQL = f"""
CREATE OR REPLACE FUNCTION {FUNCTION_NAME}()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF COALESCE(current_setting('pointage.recalcul_heures_sup', true), '') <> 'on'
       AND OLD.heures_supplementaires IS NOT NULL
       AND NEW.heures_supplementaires IS DISTINCT FROM OLD.heures_supplementaires
       AND NEW.heure_arrivee IS NOT DISTINCT FROM OLD.heure_arrivee
       AND NEW.heure_depart IS NOT DISTINCT FROM OLD.heure_depart
       AND NEW.date_pointage IS NOT DISTINCT FROM OLD.date_pointage
       AND NEW.date_depart IS NOT DISTINCT FROM OLD.date_depart
       AND NEW.site_id IS NOT DISTINCT FROM OLD.site_id
       AND NEW.periode IS NOT DISTINCT FROM OLD.periode
       AND NEW.type_journee IS NOT DISTINCT FROM OLD.type_journee
    THEN
        NEW.heures_supplementaires := OLD.heures_supplementaires;
    END IF;

    RETURN NEW;
END;
$$;
"""

# Retour à la fonction de 0014 (le trigger lui-même n'est pas recréé :
# il appelle toujours la même fonction).
REVERSE_SQL = f"""
CREATE OR REPLACE FUNCTION {FUNCTION_NAME}()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    IF OLD.heures_supplementaires IS NOT NULL
       AND NEW.heures_supplementaires IS DISTINCT FROM OLD.heures_supplementaires
       AND NEW.heure_depart IS NOT DISTINCT FROM OLD.heure_depart
       AND NEW.date_pointage IS NOT DISTINCT FROM OLD.date_pointage
       AND NEW.site_id IS NOT DISTINCT FROM OLD.site_id
       AND NEW.periode IS NOT DISTINCT FROM OLD.periode
    THEN
        NEW.heures_supplementaires := OLD.heures_supplementaires;
    END IF;

    RETURN NEW;
END;
$$;
"""


class Migration(migrations.Migration):
    dependencies = [
        ("pointage", "0033_employe_heures_supplementaires_autorisees"),
    ]

    operations = [
        migrations.RunSQL(FORWARD_SQL, REVERSE_SQL),
    ]
