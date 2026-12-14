# pointage/utils.py
#
# CORRECTIONS :
#   - calculer_retards_mensuels : utilise les vrais champs (retard, heures_travaillees)
#   - generer_rapport_pointage  : utilise les vrais champs
#   - generer_pointages_mensuels: supprimée (anti-pattern — voir commentaire)
#   + NOUVEAU : cloture_journee (détection des scans manquants en fin de journée)

from datetime import datetime, timedelta
from .models import Pointage


# ─── Export Excel ─────────────────────────────────────────────────────────────

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def excel_safe(value):
    """Empêche qu'un texte saisi (nom, site…) soit interprété comme formule.

    openpyxl écrit comme formule toute chaîne qui commence par « = » ; Excel et
    LibreOffice interprètent aussi « + - @ ». On préfixe d'une apostrophe, qui
    n'est pas affichée dans la cellule.
    """
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


def heures_sup_payables(*pointages) -> timedelta:
    """Somme des heures supplémentaires calculées par le modèle ET validées RH.

    Seule définition des heures sup utilisée par les exports : le calcul
    « temps travaillé − durée de référence » ignorait l'horaire du site,
    l'autorisation employé, la validation RH et les jours fériés.
    """
    total = timedelta()
    for pointage in pointages:
        if pointage and pointage.heures_supplementaires_autorisees and pointage.heures_supplementaires:
            total += pointage.heures_supplementaires
    return total


# ─── Calcul des retards mensuels ──────────────────────────────────────────────

def calculer_retards_mensuels(employe, mois: int, annee: int) -> dict:
    """Calcule les totaux de retards pour un employé sur un mois."""
    premier_jour = datetime(annee, mois, 1).date()
    if mois == 12:
        dernier_jour = datetime(annee + 1, 1, 1).date() - timedelta(days=1)
    else:
        dernier_jour = datetime(annee, mois + 1, 1).date() - timedelta(days=1)

    pointages = Pointage.objects.filter(
        employe=employe,
        date_pointage__gte=premier_jour,
        date_pointage__lte=dernier_jour,
        periode__in=['matin', 'apres_midi'],  # exclure les gardes de nuit
    )

    total_retard = timedelta()
    jours_retard = 0

    for pointage in pointages:
        if pointage.retard and pointage.retard > timedelta(0):
            total_retard += pointage.retard
            jours_retard += 1

    return {
        'total_retard':   total_retard,
        'jours_retard':   jours_retard,
        'moyenne_retard': total_retard / jours_retard if jours_retard > 0 else timedelta(0),
    }


# ─── Rapport de pointage ──────────────────────────────────────────────────────

def generer_rapport_pointage(debut, fin, site_id=None) -> list:
    """Génère un rapport détaillé des pointages pour une période."""
    pointages = Pointage.objects.filter(
        date_pointage__gte=debut,
        date_pointage__lte=fin
    ).select_related('employe', 'site')

    if site_id:
        pointages = pointages.filter(site_id=site_id)

    donnees = []
    for p in pointages:
        donnees.append({
            'date':               p.date_pointage,
            'employe':            str(p.employe),
            'matricule':          p.employe.matricule,
            'site':               p.site.nom if p.site else '',
            'periode':            p.get_periode_display(),
            'heure_arrivee':      p.heure_arrivee,
            'heure_depart':       p.heure_depart,
            'retard':             p.retard,
            'heures_travaillees': p.heures_travaillees or timedelta(),
            'statut':             p.get_statut_display(),
        })

    return donnees


# ─── Clôture de journée ───────────────────────────────────────────────────────

def cloture_journee(date) -> dict:
    """Signale au RH les pointages restés ouverts à la fin de la journée.

    - pointage de jour (matin / après-midi) avec arrivée mais sans sortie ;
    - garde commencée ce jour-là ou avant et toujours ouverte plus de 24 h
      après son début (elle ne peut plus être clôturée par un scan).

    Une seule anomalie ouverte par pointage : relancer la commande ne crée
    pas de doublon. Rien n'est modifié dans les pointages eux-mêmes.
    """
    from django.utils import timezone

    from .anomalies import enregistrer_anomalie
    from .models import AnomaliePointage

    def deja_signale(pointage):
        return AnomaliePointage.objects.filter(
            type=AnomaliePointage.TYPE_SORTIE_MANQUANTE,
            statut=AnomaliePointage.STATUT_OUVERTE,
            contexte__pointage_id=pointage.pk,
        ).exists()

    ouverts_jour = list(Pointage.objects.filter(
        date_pointage=date, periode__in=['matin', 'apres_midi'],
        heure_arrivee__isnull=False, heure_depart__isnull=True,
    ).select_related('employe', 'site'))

    limite_garde = date - timedelta(days=1)
    gardes_ouvertes = list(Pointage.objects.filter(
        periode='nuit', type_journee='garde', date_pointage__lte=limite_garde,
        heure_arrivee__isnull=False, heure_depart__isnull=True,
    ).select_related('employe', 'site'))

    alertes = 0
    for pointage in ouverts_jour + gardes_ouvertes:
        if deja_signale(pointage):
            continue
        libelle = 'la garde' if pointage.periode == 'nuit' else f"la période {pointage.get_periode_display().lower()}"
        enregistrer_anomalie(
            AnomaliePointage.TYPE_SORTIE_MANQUANTE,
            message=(
                f"Aucune sortie pointée pour {libelle} du "
                f"{pointage.date_pointage.strftime('%d/%m/%Y')} (arrivée "
                f"{pointage.heure_arrivee.strftime('%H:%M')}). Correction RH nécessaire."
            ),
            employe=pointage.employe,
            site=pointage.site,
            date_pointage=pointage.date_pointage,
            pointage=pointage,
            contexte={
                'periode': pointage.periode,
                'detecte_le': timezone.localtime(timezone.now()).isoformat(),
            },
        )
        alertes += 1

    employes = {p.employe_id for p in Pointage.objects.filter(date_pointage=date)}
    return {'employes_verifies': len(employes), 'alertes_crees': alertes}


# ─── NOTE : generer_pointages_mensuels supprimée ─────────────────────────────
#
# L'ancienne fonction créait des objets Pointage vides (statut='absent') pour
# tous les jours ouvrés du mois à l'avance. Ce pattern est un anti-pattern car :
#   - Il crée ~20 enregistrements par employé par mois même sans aucun scan
#   - Il fausse les comptages (présents / absents) dans le dashboard
#   - Les absences sont implicites : absence de scan = absent
#
# Si vous avez besoin de marquer des congés ou absences planifiées, créez un
# modèle dédié CongeAbsence(employe, date_debut, date_fin, type) séparé.
