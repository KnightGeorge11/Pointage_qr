# pointage/context_processors.py

from django.utils import timezone
from datetime import timedelta
from django.contrib.admin.models import LogEntry
from django.db.models import Count, Q
from .models import (
    Employe, Pointage, AnomaliePointage, AnomalieTraitement,
    Poste, PointageAudit, DemandeModification,
)
from .anomalies import compter_anomalies_ouvertes


def _is_rh_request(request):
    """Retourne True uniquement pour une requête authentifiée provenant du RH."""
    user = getattr(request, 'user', None)
    return bool(
        getattr(user, 'is_authenticated', False)
        and (getattr(user, 'is_superuser', False) or getattr(user, 'role', None) == 'admin')
        and request.path.startswith('/admin/')
        and not request.path.startswith('/admin/login/')
    )


def dashboard_context(request):
    """Fournit les données statistiques pour le dashboard Jazzmin.

    Seule la page d'accueil de l'admin (templates/admin/index.html) les
    affiche : les calculer sur chaque page de l'admin coûtait une quinzaine
    de requêtes par page pour rien.
    """
    if not _is_rh_request(request) or request.path != '/admin/':
        return {}

    today = timezone.localtime(timezone.now()).date()

    total_employes = Employe.objects.filter(actif=True).count()
    today_pointages = Pointage.objects.filter(date_pointage=today)
    presents_aujourdhui = today_pointages.values('employe').distinct().count()
    retards_aujourdhui = today_pointages.filter(
        periode__in=['matin', 'apres_midi'], retard__gt=timedelta(0)
    ).count()
    absents_aujourdhui = total_employes - presents_aujourdhui

    gardes_en_cours = Pointage.objects.filter(
        periode='nuit', type_journee='garde', heure_arrivee__isnull=False,
        heure_depart__isnull=True,
        date_pointage__gte=today - timedelta(days=1), date_pointage__lte=today,
    ).count()

    anomalies_ouvertes = compter_anomalies_ouvertes()
    pointages_incomplets = Pointage.objects.filter(
        heure_arrivee__isnull=False, heure_depart__isnull=True,
        date_pointage__lt=today,
    ).count()

    jours_labels = ['Lun', 'Mar', 'Mer', 'Jeu', 'Ven', 'Sam', 'Dim']
    today_weekday = today.weekday()
    start_of_week = today - timedelta(days=today_weekday)
    periode_actif = ('matin', 'apres_midi')
    full_start = start_of_week - timedelta(weeks=3)
    full_end = start_of_week + timedelta(days=6)

    lignes = list(
        Pointage.objects.filter(date_pointage__gte=full_start, date_pointage__lte=full_end)
        .values('date_pointage', 'employe_id', 'periode', 'retard')
    )

    weekly_presents, weekly_absents, weekly_retards = [], [], []
    for i in range(7):
        jour = start_of_week + timedelta(days=i)
        lignes_jour = [l for l in lignes if l['date_pointage'] == jour]
        presents = len({l['employe_id'] for l in lignes_jour})
        retards = sum(
            1 for l in lignes_jour
            if l['periode'] in periode_actif and l['retard'] and l['retard'] > timedelta(0)
        )
        weekly_presents.append(presents)
        weekly_absents.append(total_employes - presents)
        weekly_retards.append(retards)

    evolution_labels, evolution_presence, evolution_ponctualite = [], [], []
    for i in range(3, -1, -1):
        week_start = start_of_week - timedelta(weeks=i)
        week_end = week_start + timedelta(days=6)
        evolution_labels.append(f"Sem. {week_start.strftime('%d/%m')}")
        lignes_semaine = [l for l in lignes if week_start <= l['date_pointage'] <= week_end]
        employes_semaine = len({l['employe_id'] for l in lignes_semaine})
        taux_presence = round((employes_semaine / total_employes) * 100, 1) if total_employes > 0 else 0.0
        lignes_actives = [l for l in lignes_semaine if l['periode'] in periode_actif]
        pointages_sans_retard = sum(
            1 for l in lignes_actives if not l['retard'] or l['retard'] == timedelta(0)
        )
        total_pointages = len(lignes_actives)
        taux_ponctualite = round((pointages_sans_retard / total_pointages) * 100, 1) if total_pointages > 0 else 0.0
        evolution_presence.append(taux_presence)
        evolution_ponctualite.append(taux_ponctualite)

    postes_data = []
    postes_qs = Poste.objects.annotate(
        employes_count=Count('employes', filter=Q(employes__actif=True))
    ).filter(employes_count__gt=0)
    for poste in postes_qs:
        postes_data.append({
            'nom': poste.nom,
            'count': poste.employes_count,
            'couleur': poste.couleur or '#2563EB'
        })

    # Historique Django standard.
    logs_recents = LogEntry.objects.select_related('user', 'content_type').order_by('-action_time')[:20]
    logs_detailed = []
    for log in logs_recents:
        logs_detailed.append({
            'id': log.id,
            'user': log.user,
            'action_time': log.action_time,
            'action_flag': log.action_flag,
            'action_display': log.get_action_flag_display(),
            'content_type': log.content_type,
            'object_repr': log.object_repr,
            'object_id': log.object_id,
            'change_message': log.change_message,
            'is_addition': log.action_flag == 1,
            'is_change': log.action_flag == 2,
            'is_deletion': log.action_flag == 3,
        })

    # Journal immuable des créations/corrections/suppressions de pointages.
    # Il est fusionné au flux déjà affiché par templates/admin/index.html :
    # aucune dépendance au JavaScript ni à collectstatic.
    audits_recents = PointageAudit.objects.select_related(
        'pointage__employe', 'administrateur'
    ).order_by('-created_at')[:20]
    for audit in audits_recents:
        employe = (
            audit.pointage.employe.get_nom_complet()
            if audit.pointage and audit.pointage.employe
            else 'Employé inconnu'
        )
        if audit.action == PointageAudit.ACTION_CREATE:
            action_label = 'Audit — Création'
        elif audit.action == PointageAudit.ACTION_UPDATE:
            action_label = 'Audit — Modification'
        elif audit.action == PointageAudit.ACTION_DELETE:
            action_label = 'Audit — Suppression'
        else:
            action_label = f'Audit — {audit.get_action_display()}'

        logs_detailed.append({
            'id': f'audit-{audit.pk}',
            'user': audit.administrateur,
            'action_time': audit.created_at,
            'action_flag': 2,
            'action_display': action_label,
            'content_type': None,
            'object_repr': f'{employe} · Pointage #{audit.pointage_id}' if audit.pointage_id else employe,
            'object_id': audit.pointage_id,
            'change_message': f'Motif : {audit.motif or "—"}',
            'is_addition': audit.action == PointageAudit.ACTION_CREATE,
            'is_change': audit.action == PointageAudit.ACTION_UPDATE,
            'is_deletion': audit.action == PointageAudit.ACTION_DELETE,
        })

    # Les workflows métier hors CRUD Django (traitement d'anomalie et
    # validation/refus d'une demande) ne créent pas de LogEntry automatiquement.
    # Leurs propres tables restent la source de vérité ; on les projette ici
    # dans le même flux d'activité du dashboard afin que les décisions RH ne
    # disparaissent pas de l'historique visible.
    traitements_recents = AnomalieTraitement.objects.select_related(
        'anomalie__employe', 'administrateur'
    ).order_by('-date_traitement')[:20]
    for traitement in traitements_recents:
        anomalie = traitement.anomalie
        cible = (
            anomalie.employe.get_nom_complet()
            if anomalie and anomalie.employe
            else (anomalie.matricule_scanne if anomalie else 'Anomalie')
        )
        logs_detailed.append({
            'id': f'anomalie-traitement-{traitement.pk}',
            'user': traitement.administrateur,
            'action_time': traitement.date_traitement,
            'action_flag': 2,
            'action_display': f'Anomalie — {traitement.get_type_action_display()}',
            'content_type': None,
            'object_repr': f'{cible} · Anomalie #{anomalie.pk}' if anomalie else 'Anomalie',
            'object_id': anomalie.pk if anomalie else None,
            'change_message': f'Commentaire : {traitement.commentaire or "—"}',
            'is_addition': False,
            'is_change': True,
            'is_deletion': False,
        })

    demandes_traitees = DemandeModification.objects.select_related(
        'demandeur', 'traitee_par'
    ).filter(date_traitement__isnull=False).order_by('-date_traitement')[:20]
    for demande in demandes_traitees:
        cible = f'{demande.get_cible_display()} #{demande.cible_id}' if demande.cible_id else demande.get_cible_display()
        logs_detailed.append({
            'id': f'demande-traitement-{demande.pk}',
            'user': demande.traitee_par,
            'action_time': demande.date_traitement,
            'action_flag': 2,
            'action_display': f'Demande — {demande.get_statut_display()}',
            'content_type': None,
            'object_repr': cible,
            'object_id': demande.cible_id,
            'change_message': f'Demande #{demande.pk} · {demande.get_type_action_display()} par {demande.demandeur}',
            'is_addition': False,
            'is_change': True,
            'is_deletion': False,
        })

    logs_detailed.sort(key=lambda item: item['action_time'] or timezone.now(), reverse=True)
    logs_detailed = logs_detailed[:30]

    pointages_recents = Pointage.objects.select_related('employe', 'site').order_by('-date_creation')[:10]
    pointages_data = []
    for p in pointages_recents:
        pointages_data.append({
            'id': p.id,
            'employe': p.employe.get_nom_complet(),
            'matricule': p.employe.matricule,
            'date': p.date_pointage,
            'periode': p.get_periode_display(),
            'heure_arrivee': p.heure_arrivee.strftime('%H:%M') if p.heure_arrivee else '—',
            'heure_depart': p.heure_depart.strftime('%H:%M') if p.heure_depart else '—',
            'site': p.site.nom if p.site else '—',
            'statut': p.statut,
            'statut_display': p.get_statut_display(),
            'retard': p.get_retard_minutes() if p.retard else 0,
        })

    anomalies_recentes = AnomaliePointage.objects.select_related('employe', 'site').order_by('-created_at')[:10]
    anomalies_data = []
    for a in anomalies_recentes:
        anomalies_data.append({
            'id': a.id,
            'type': a.type,
            'type_display': a.get_type_display(),
            'employe': a.employe.get_nom_complet() if a.employe else None,
            'matricule': a.employe.matricule if a.employe else a.matricule_scanne,
            'message': a.message,
            'created_at': a.created_at,
            'statut': a.statut,
            'statut_display': a.get_statut_display(),
            'gravite': a.gravite,
            'gravite_display': a.get_gravite_display(),
        })

    return {
        'total_employes': total_employes,
        'presents_aujourdhui': presents_aujourdhui,
        'absents_aujourdhui': absents_aujourdhui,
        'retards_aujourdhui': retards_aujourdhui,
        'gardes_en_cours': gardes_en_cours,
        'anomalies_ouvertes': anomalies_ouvertes,
        'weekly_labels': jours_labels,
        'weekly_presents': weekly_presents,
        'weekly_absents': weekly_absents,
        'weekly_retards': weekly_retards,
        'evolution_labels': evolution_labels,
        'evolution_presence': evolution_presence,
        'evolution_ponctualite': evolution_ponctualite,
        'postes_data': postes_data,
        'logs_detailed': logs_detailed,
        'logs_recents': logs_recents,
        'audits_recents': audits_recents,
        'pointages_data': pointages_data,
        'pointages_recents': pointages_recents,
        'anomalies_data': anomalies_data,
        'anomalies_recentes': anomalies_recentes,
        'pointages_incomplets': pointages_incomplets,
    }


def admin_badge_counts(request):
    """Fournit les compteurs pour les badges de la sidebar Jazzmin."""
    if not _is_rh_request(request):
        return {}

    demandes_attente = DemandeModification.objects.filter(statut='en_attente').count()
    anomalies_ouvertes = AnomaliePointage.objects.filter(
        statut=AnomaliePointage.STATUT_OUVERTE
    ).count()

    return {
        'demandes_attente': demandes_attente,
        'anomalies_ouvertes': anomalies_ouvertes,
    }
