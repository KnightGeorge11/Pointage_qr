"""Recalcul explicite et audité des heures supplémentaires.

Pourquoi : la migration 0020 avait remis à 0 toutes les heures sup non encore
autorisées, puis le trigger de gel (0014) empêchait tout recalcul ultérieur.
Un jour férié ajouté après coup, ou un employé autorisé après coup, ne
changeait donc jamais les pointages existants.

Par défaut la commande n'écrit rien : elle affiche les écarts. Avec
``--appliquer``, elle lève le gel pour sa seule transaction
(``SET LOCAL pointage.recalcul_heures_sup = 'on'``, voir migration 0034) et
trace chaque changement dans PointageAudit.

Exemple :
    python manage.py recalculer_heures_supplementaires --debut 2026-06-01 --fin 2026-11-30
    python manage.py recalculer_heures_supplementaires --debut 2026-06-01 --fin 2026-11-30 --appliquer
"""

from contextlib import contextmanager
from datetime import datetime, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from pointage.models import Pointage, PointageAudit


@contextmanager
def gel_heures_sup_leve():
    """Lève le gel des heures sup (migration 0034) le temps du bloc.

    Le réglage est local à la transaction ; on le remet quand même à vide en
    sortie, car le bloc peut s'exécuter dans une transaction plus large.
    """
    if connection.vendor != "postgresql":
        yield
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT set_config('pointage.recalcul_heures_sup', 'on', true)")
    try:
        yield
    finally:
        with connection.cursor() as cursor:
            cursor.execute("SELECT set_config('pointage.recalcul_heures_sup', '', true)")


def _format(duree):
    if duree is None:
        return "—"
    secondes = int(duree.total_seconds())
    return f"{secondes // 3600}h{(secondes % 3600) // 60:02d}"


class Command(BaseCommand):
    help = "Recalcule les heures supplémentaires figées (aperçu par défaut, --appliquer pour écrire)."

    def add_arguments(self, parser):
        parser.add_argument("--debut", required=True, help="Date de début (AAAA-MM-JJ)")
        parser.add_argument("--fin", required=True, help="Date de fin incluse (AAAA-MM-JJ)")
        parser.add_argument("--matricule", help="Limiter à un employé")
        parser.add_argument("--appliquer", action="store_true", help="Écrire les nouveaux montants")
        parser.add_argument(
            "--motif",
            default="Recalcul des heures supplémentaires (commande recalculer_heures_supplementaires)",
            help="Motif enregistré dans l'audit",
        )

    def handle(self, *args, **options):
        try:
            debut = datetime.strptime(options["debut"], "%Y-%m-%d").date()
            fin = datetime.strptime(options["fin"], "%Y-%m-%d").date()
        except ValueError as exc:
            raise CommandError("Dates attendues au format AAAA-MM-JJ.") from exc
        if fin < debut:
            raise CommandError("La date de fin précède la date de début.")

        pointages = Pointage.objects.filter(
            date_pointage__gte=debut, date_pointage__lte=fin,
        ).select_related("employe", "site").order_by("date_pointage", "employe__matricule", "periode")
        if options.get("matricule"):
            pointages = pointages.filter(employe__matricule=options["matricule"])

        ecarts = []
        for pointage in pointages:
            ancien = pointage.heures_supplementaires
            pointage.calculer_heures_supplementaires()
            nouveau = pointage.heures_supplementaires or timedelta(0)
            if (ancien or timedelta(0)) != nouveau:
                ecarts.append((pointage, ancien, nouveau))

        for pointage, ancien, nouveau in ecarts:
            self.stdout.write(
                f"{pointage.date_pointage} {pointage.employe.matricule:<12} {pointage.periode:<10} "
                f"{_format(ancien)} → {_format(nouveau)}"
            )
        self.stdout.write(f"{len(ecarts)} pointage(s) à corriger sur {pointages.count()} examiné(s).")

        if not options["appliquer"]:
            self.stdout.write(self.style.WARNING("Aperçu seulement : relancez avec --appliquer pour écrire."))
            return
        if not ecarts:
            return

        with transaction.atomic(), gel_heures_sup_leve():
            for pointage, ancien, nouveau in ecarts:
                Pointage.objects.filter(pk=pointage.pk).update(heures_supplementaires=nouveau)
                PointageAudit.objects.create(
                    pointage=pointage,
                    action=PointageAudit.ACTION_UPDATE,
                    avant={"heures_supplementaires": _format(ancien)},
                    apres={"heures_supplementaires": _format(nouveau)},
                    motif=options["motif"],
                )

        self.stdout.write(self.style.SUCCESS(f"{len(ecarts)} pointage(s) recalculé(s) et audité(s)."))
