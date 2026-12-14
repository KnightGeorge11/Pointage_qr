from django.db import models
import qrcode
from io import BytesIO
from django.core.files import File
from django.core.exceptions import ValidationError
import uuid
from datetime import timedelta, datetime, time
from django.utils import timezone
from typing import Optional
from django.contrib.auth.models import AbstractUser


class Poste(models.Model):
    nom         = models.CharField(max_length=100, unique=True)
    description = models.TextField(blank=True)
    couleur     = models.CharField(max_length=20, default='#4361ee')

    def __str__(self):
        return self.nom

    class Meta:
        ordering        = ['nom']
        verbose_name    = "Poste"
        verbose_name_plural = "Postes"


class Site(models.Model):
    nom                       = models.CharField(max_length=100)
    adresse                   = models.TextField()
    heure_ouverture_matin     = models.TimeField(default='08:00')
    heure_fermeture_matin     = models.TimeField(default='12:00')
    heure_ouverture_apres_midi = models.TimeField(default='13:00')
    heure_fermeture_apres_midi = models.TimeField(default='17:00')
    tolerance_minutes          = models.PositiveSmallIntegerField(
        null=True, blank=True,
        verbose_name="Tolérance (minutes)",
        help_text="Marge acceptée avant/après les horaires du site pour "
                   "accepter un scan (ex : arriver 10 min avant l'ouverture "
                   "reste accepté). Laisser vide pour utiliser la valeur "
                   "par défaut du système (30 min).",
    )
    heure_debut_garde = models.TimeField(
        null=True, blank=True,
        verbose_name="Début de garde",
        help_text="Début de la plage de garde. Laisser vide pour utiliser la configuration globale.",
    )
    heure_fin_garde = models.TimeField(
        null=True, blank=True,
        verbose_name="Fin de garde",
        help_text="Fin de la plage de garde. Une fin plus tôt que le début signifie une garde traversant minuit.",
    )
    seuil_depart_anticipe_minutes = models.PositiveSmallIntegerField(
        null=True, blank=True,
        verbose_name="Seuil départ anticipé (minutes)",
        help_text="Nombre de minutes avant la fermeture officielle "
                   "au-delà duquel une sortie déclenche une anomalie "
                   "\"Départ anticipé\". Laisser vide pour utiliser la "
                   "valeur par défaut du système (15 min).",
    )

    def __str__(self):
        return f"{self.nom} - {self.adresse[:30]}..."

    def get_horaires_garde(self) -> tuple:
        """Retourne la plage de garde du site, sinon la configuration globale."""
        configuration = ConfigurationPointage.get_solo()
        debut = self.heure_debut_garde or configuration.heure_debut_garde
        fin = self.heure_fin_garde or configuration.heure_fin_garde
        return debut, fin

    def get_horaires_pour_periode(self, periode: str) -> tuple:
        if periode == 'matin':
            return self.heure_ouverture_matin, self.heure_fermeture_matin
        elif periode == 'apres_midi':
            return self.heure_ouverture_apres_midi, self.heure_fermeture_apres_midi
        return None, None

    def clean(self):
        super().clean()
        errors = {}

        # Un horaire normal ne peut pas avoir sa fermeture avant (ou égale à)
        # son ouverture. Sans cette validation, le CRUD admin pouvait
        # enregistrer un site incohérent que le moteur de pointage rejetait
        # ensuite seulement au moment du scan.
        if self.heure_fermeture_matin <= self.heure_ouverture_matin:
            errors['heure_fermeture_matin'] = (
                "La fermeture du matin doit être après l'ouverture du matin."
            )
        if self.heure_fermeture_apres_midi <= self.heure_ouverture_apres_midi:
            errors['heure_fermeture_apres_midi'] = (
                "La fermeture de l'après-midi doit être après son ouverture."
            )

        if (self.heure_debut_garde is None) != (self.heure_fin_garde is None):
            errors.update({
                'heure_debut_garde': (
                    "Renseignez les deux horaires de garde ou laissez les deux "
                    "vides pour utiliser la configuration globale."
                ),
                'heure_fin_garde': (
                    "Renseignez les deux horaires de garde ou laissez les deux "
                    "vides pour utiliser la configuration globale."
                ),
            })
        if self.heure_debut_garde is not None and self.heure_fin_garde == self.heure_debut_garde:
            errors['heure_fin_garde'] = "La fin de garde doit être différente du début."

        if errors:
            raise ValidationError(errors)

    class Meta:
        ordering        = ['nom']
        verbose_name    = "Site"
        verbose_name_plural = "Sites"


class ConfigurationPointage(models.Model):
    """Paramètres globaux du moteur de pointage, modifiables par le RH.

    Une seule ligne existe : elle centralise les règles qui ne dépendent
    pas d'un site particulier, notamment la fenêtre opérationnelle globale.
    """
    heure_debut_systeme = models.TimeField(
        default=time(5, 0),
        verbose_name="Début de la plage système",
        help_text="Aucun scan normal n'est accepté avant cette heure.",
    )
    heure_debut_garde = models.TimeField(
        default='20:00',
        verbose_name="Début de garde par défaut",
        help_text="Utilisée par les sites qui n'ont pas d'horaire de garde spécifique.",
    )
    heure_fin_garde = models.TimeField(
        default='06:00',
        verbose_name="Fin de garde par défaut",
        help_text="Une fin plus tôt que le début signifie une garde traversant minuit.",
    )
    heure_fin_systeme = models.TimeField(
        default=time(23, 0),
        verbose_name="Fin de la plage système",
        help_text="Aucun scan normal n'est accepté après cette heure.",
    )
    heure_bascule_apres_midi = models.TimeField(
        default='12:00',
        verbose_name="Bascule matin → après-midi",
        help_text="Heure utilisée par l'interface Web pour déterminer l'affichage de la période courante.",
    )
    tolerance_minutes_defaut = models.PositiveSmallIntegerField(
        default=30,
        verbose_name="Tolérance par défaut (minutes)",
        help_text="Utilisée par les sites qui n'ont pas de tolérance spécifique.",
    )
    seuil_depart_anticipe_minutes_defaut = models.PositiveSmallIntegerField(
        default=15,
        verbose_name="Seuil départ anticipé par défaut (minutes)",
        help_text="Utilisé par les sites qui n'ont pas de seuil spécifique.",
    )
    duree_journee_reference = models.DurationField(
        default=timedelta(hours=8),
        verbose_name="Durée de référence d'une journée",
        help_text="Utilisée pour les synthèses et exports qui comparent le temps travaillé à une journée de référence.",
    )

    def __str__(self):
        return "Configuration du pointage"

    def clean(self):
        errors = {}
        if self.heure_fin_systeme <= self.heure_debut_systeme:
            errors['heure_fin_systeme'] = (
                "La fin de la plage système doit être après son début."
            )
        if self.heure_fin_garde == self.heure_debut_garde:
            errors['heure_fin_garde'] = (
                "La fin de la plage de garde doit être différente de son début."
            )
        if not self.heure_bascule_apres_midi:
            errors['heure_bascule_apres_midi'] = (
                "L'heure de bascule matin → après-midi est obligatoire."
            )
        if self.tolerance_minutes_defaut < 0:
            errors['tolerance_minutes_defaut'] = (
                "La tolérance par défaut ne peut pas être négative."
            )
        if self.seuil_depart_anticipe_minutes_defaut < 0:
            errors['seuil_depart_anticipe_minutes_defaut'] = (
                "Le seuil de départ anticipé ne peut pas être négatif."
            )
        if self.duree_journee_reference <= timedelta(0):
            errors['duree_journee_reference'] = (
                "La durée de référence d'une journée doit être supérieure à zéro."
            )
        if errors:
            raise ValidationError(errors)

    def save(self, *args, **kwargs):
        self.pk = 1
        self.full_clean()
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError(
            "La configuration du pointage ne peut pas être supprimée."
        )

    @classmethod
    def get_solo(cls):
        obj, _ = cls.objects.get_or_create(pk=1)
        return obj

    class Meta:
        verbose_name = "Configuration du pointage"
        verbose_name_plural = "Configuration du pointage"


class JourFerie(models.Model):
    """Jour férié déclaré par le RH.

    Cette table constitue le calendrier de référence. Un jour férié actif
    n'interdit pas le pointage : le travail réellement effectué sur ce jour
    est automatiquement calculé comme heures supplémentaires.
    """
    date = models.DateField(unique=True, verbose_name="Date")
    nom = models.CharField(max_length=150, verbose_name="Libellé")
    actif = models.BooleanField(default=True, verbose_name="Actif")

    def __str__(self):
        return f"{self.date:%d/%m/%Y} — {self.nom}"

    @classmethod
    def est_ferie(cls, date_pointage) -> bool:
        return cls.objects.filter(date=date_pointage, actif=True).exists()

    class Meta:
        ordering = ['date']
        verbose_name = "Jour férié"
        verbose_name_plural = "Jours fériés"


class Employe(models.Model):
    poste           = models.ForeignKey(Poste, on_delete=models.SET_NULL, null=True, blank=True, related_name='employes')
    nom             = models.CharField(max_length=100)
    prenom          = models.CharField(max_length=100)
    matricule       = models.CharField(max_length=50, unique=True)
    email           = models.EmailField(blank=True, verbose_name="E-mail")
    telephone       = models.CharField(max_length=30, blank=True, verbose_name="Téléphone")
    qr_code         = models.ImageField(upload_to='qr_codes/', blank=True, null=True)
    qr_code_token   = models.UUIDField(default=uuid.uuid4, editable=False, unique=True)
    date_creation   = models.DateTimeField(auto_now_add=True)
    actif           = models.BooleanField(default=True)
    heures_supplementaires_autorisees = models.BooleanField(
        default=False,
        verbose_name='Heures supplémentaires autorisées',
        help_text='Autorise cet employé à effectuer des heures supplémentaires. La validation de chaque pointage reste gérée séparément par la RH.',
    )

    def __str__(self):
        return f"{self.prenom} {self.nom} ({self.matricule})"

    def save(self, *args, **kwargs):
        matricule_a_change = False
        if self.pk:
            ancien_matricule = Employe.objects.filter(pk=self.pk).values_list('matricule', flat=True).first()
            if ancien_matricule is not None and ancien_matricule != self.matricule:
                matricule_a_change = True

        if not self.qr_code or matricule_a_change:
            self.generer_qr_code()
        super().save(*args, **kwargs)

    def generer_qr_code(self):
        qr = qrcode.QRCode(
            version=1,
            error_correction=qrcode.constants.ERROR_CORRECT_L,
            box_size=10,
            border=4,
        )
        data = f"EMPLOYE:{self.matricule}:{self.qr_code_token}"
        qr.add_data(data)
        qr.make(fit=True)
        img      = qr.make_image(fill_color="black", back_color="white")
        buffer   = BytesIO()
        img.save(buffer, format='PNG')
        filename = f'qr_code_{self.matricule}.png'
        self.qr_code.save(filename, File(buffer), save=False)

    def get_nom_complet(self) -> str:
        return f"{self.prenom} {self.nom}"

    def est_present_aujourdhui(self) -> bool:
        today = timezone.localtime(timezone.now()).date()
        return self.pointages.filter(date_pointage=today).exists()

    def get_pointages_du_jour(self, date: Optional[datetime.date] = None):
        if date is None:
            date = timezone.localtime(timezone.now()).date()
        return self.pointages.filter(date_pointage=date).select_related('site')

    def get_statut_journee(self, date: Optional[datetime.date] = None) -> dict:
        if date is None:
            date = timezone.localtime(timezone.now()).date()

        statut = {
            'date': date,
            'employe': {
                'id':          self.id,
                'nom_complet': self.get_nom_complet(),
                'matricule':   self.matricule,
                'poste':       self.poste.nom if self.poste else None,
            },
            'matin':      {'present': False, 'heure_arrivee': None, 'heure_depart': None, 'site': None},
            'apres_midi': {'present': False, 'heure_arrivee': None, 'heure_depart': None, 'site': None},
            'nuit':       {'present': False, 'heure_arrivee': None, 'heure_depart': None, 'site': None, 'type_journee': None},
        }

        for pointage in self.get_pointages_du_jour(date):
            if pointage.periode == 'matin':
                statut['matin'].update({
                    'present': True,
                    'heure_arrivee': pointage.heure_arrivee,
                    'heure_depart':  pointage.heure_depart,
                    'site':          pointage.site.nom if pointage.site else None,
                })
            elif pointage.periode == 'apres_midi':
                statut['apres_midi'].update({
                    'present': True,
                    'heure_arrivee': pointage.heure_arrivee,
                    'heure_depart':  pointage.heure_depart,
                    'site':          pointage.site.nom if pointage.site else None,
                })
            elif pointage.periode == 'nuit':
                statut['nuit'].update({
                    'present':       True,
                    'heure_arrivee': pointage.heure_arrivee,
                    'heure_depart':  pointage.heure_depart,
                    'site':          pointage.site.nom if pointage.site else None,
                    'type_journee':  pointage.type_journee,
                })

        return statut

    def get_heures_travaillees_jour(self, date: Optional[datetime.date] = None) -> timedelta:
        if date is None:
            date = timezone.localtime(timezone.now()).date()
        total = timedelta()
        for pointage in self.get_pointages_du_jour(date):
            if pointage.heures_travaillees:
                total += pointage.heures_travaillees
        return total

    class Meta:
        ordering        = ['nom', 'prenom']
        verbose_name    = "Employé"
        verbose_name_plural = "Employés"
        indexes = [
            models.Index(fields=['matricule', 'actif']),
        ]


# Retard au-delà duquel un pointage matin/après-midi prend le statut « retard ».
SEUIL_STATUT_RETARD = timedelta(minutes=5)


class Pointage(models.Model):
    PERIODE_CHOICES = [
        ('matin',      'Matin'),
        ('apres_midi', 'Après-midi'),
        ('nuit',       'Nuit'),
    ]

    TYPE_JOURNEE_CHOICES = [
        ('normal', 'Journée normale'),
        ('garde',  'Garde de nuit'),
    ]

    STATUT_CHOICES = [
        ('present', 'Présent'),
        ('absent',  'Absent'),
        ('retard',  'En retard'),
        ('congé',   'Congé'),
        ('maladie', 'Maladie'),
    ]

    employe          = models.ForeignKey(Employe, on_delete=models.PROTECT, related_name='pointages')
    site             = models.ForeignKey(Site, on_delete=models.PROTECT, related_name='pointages')
    date_pointage    = models.DateField()
    date_depart      = models.DateField(null=True, blank=True)
    periode          = models.CharField(max_length=20, choices=PERIODE_CHOICES)
    type_journee     = models.CharField(max_length=20, choices=TYPE_JOURNEE_CHOICES, default='normal', db_index=True)

    heure_arrivee    = models.TimeField(null=True, blank=True)
    heure_depart     = models.TimeField(null=True, blank=True)
    retard           = models.DurationField(null=True, blank=True)
    heures_travaillees = models.DurationField(null=True, blank=True)
    heures_supplementaires = models.DurationField(null=True, blank=True)
    heures_supplementaires_autorisees = models.BooleanField(
        default=False,
        verbose_name='Heures supplémentaires autorisées',
        help_text='Une heure supplémentaire calculée n’est comptabilisée qu’après validation RH.',
    )
    heures_supplementaires_autorisees_par = models.ForeignKey(
        'CustomUser', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='heures_supplementaires_validees', db_constraint=False,
    )
    date_autorisation_heures_supplementaires = models.DateTimeField(null=True, blank=True)
    motif_autorisation_heures_supplementaires = models.TextField(blank=True)

    statut           = models.CharField(max_length=20, choices=STATUT_CHOICES, default='present')
    notes            = models.TextField(blank=True)
    date_creation    = models.DateTimeField(auto_now_add=True)
    date_modification = models.DateTimeField(auto_now=True)

    def __str__(self):
        site_nom = self.site.nom if self.site else "Aucun site"
        return f"{self.employe} - {self.date_pointage} ({self.get_periode_display()}) - {site_nom}"

    def get_display_name(self) -> str:
        return f"Pointage {self.employe.get_nom_complet()} - {self.date_pointage.strftime('%d/%m/%Y')} ({self.periode})"

    def get_duree_formatee(self) -> str:
        """Retourne la durée formatée en 'Xj XhXX' ou 'XhXX'"""
        if not self.heures_travaillees:
            return "0h00"
        total_secondes = int(self.heures_travaillees.total_seconds())
        jours = total_secondes // 86400
        heures = (total_secondes % 86400) // 3600
        minutes = (total_secondes % 3600) // 60
        
        if jours > 0:
            return f"{jours}j {heures}h{minutes:02d}"
        return f"{heures}h{minutes:02d}"

    def calculer_retard(self):
        if self.periode == 'nuit':
            self.retard = timedelta(0)
            return

        if not self.heure_arrivee or not self.site:
            self.retard = None
            return

        heure_ouverture, _ = self.site.get_horaires_pour_periode(self.periode)

        if heure_ouverture:
            arrivee_dt   = datetime.combine(self.date_pointage, self.heure_arrivee)
            ouverture_dt = datetime.combine(self.date_pointage, heure_ouverture)
            retard_brut  = arrivee_dt - ouverture_dt

            self.retard = max(retard_brut, timedelta(0))
        else:
            self.retard = timedelta(0)

    def calculer_heures_travaillees(self):
        """Calcule les heures travaillées en gérant correctement les gardes de nuit qui chevauchent minuit"""
        if not self.heure_arrivee:
            self.heures_travaillees = timedelta(0)
            return

        tz = timezone.get_current_timezone()
        
        if self.periode == 'nuit':
            if self.heure_depart:
                date_arrivee = self.date_pointage
                if self.date_depart:
                    date_depart = self.date_depart
                else:
                    date_depart = self.date_pointage
                    if self.heure_depart < self.heure_arrivee:
                        date_depart += timedelta(days=1)
                
                arrivee = timezone.make_aware(
                    datetime.combine(date_arrivee, self.heure_arrivee),
                    tz
                )
                depart = timezone.make_aware(
                    datetime.combine(date_depart, self.heure_depart),
                    tz
                )
                
                self.heures_travaillees = depart - arrivee
            else:
                # Garde encore ouverte : pas de durée tant qu'elle n'est pas
                # clôturée. L'ancien calcul « maintenant − arrivée » était
                # figé au moment du save, donc faux dès la seconde suivante
                # (et énorme pour une garde oubliée).
                self.heures_travaillees = timedelta(0)
                
        else:
            if self.heure_arrivee and self.heure_depart:
                arrivee = timezone.make_aware(
                    datetime.combine(self.date_pointage, self.heure_arrivee),
                    tz
                )
                depart = timezone.make_aware(
                    datetime.combine(self.date_pointage, self.heure_depart),
                    tz
                )
                if depart < arrivee:
                    depart += timedelta(days=1)
                self.heures_travaillees = depart - arrivee
            else:
                self.heures_travaillees = timedelta(0)

    def calculer_heures_supplementaires(self):
        """
        Calcule et FIGE les heures supplémentaires de ce pointage.

        Règles métier :
        - journée normale : seules les heures travaillées après la fermeture
          officielle de l'après-midi sont des heures supplémentaires ;
        - jour férié actif : toute la durée effectivement travaillée sur la
          date concernée est une heure supplémentaire, quelle que soit la
          période ;
        - garde de nuit : seules les portions qui tombent réellement sur un
          jour férié sont des heures supplémentaires. La date de départ de
          la garde ne suffit donc pas à classer toute la garde.
        - une garde non clôturée ne génère pas encore d'heures supplémentaires
          figées.
        """
        if not self.heure_depart or not self.site:
            self.heures_supplementaires = timedelta(0)
            return

        # L'autorisation employé est la première condition d'éligibilité.
        # La validation RH du pointage reste ensuite nécessaire pour rendre
        # les heures supplémentaires payables/exportables.
        if not self.employe_id or not self.employe.heures_supplementaires_autorisees:
            self.heures_supplementaires = timedelta(0)
            return

        if self.periode == 'nuit':
            self.heures_supplementaires = self._calculer_heures_supplementaires_garde()
            return

        if JourFerie.est_ferie(self.date_pointage):
            self.heures_supplementaires = self.heures_travaillees or timedelta(0)
            return

        if self.periode != 'apres_midi':
            self.heures_supplementaires = timedelta(0)
            return

        _, heure_fermeture = self.site.get_horaires_pour_periode('apres_midi')
        if not heure_fermeture:
            self.heures_supplementaires = timedelta(0)
            return

        depart_dt = datetime.combine(self.date_pointage, self.heure_depart)
        fermeture_dt = datetime.combine(self.date_pointage, heure_fermeture)
        self.heures_supplementaires = max(depart_dt - fermeture_dt, timedelta(0))

    def _calculer_heures_supplementaires_garde(self) -> timedelta:
        """Calcule l'intersection d'une garde avec les jours fériés actifs."""
        if not self.heure_arrivee or not self.heure_depart:
            return timedelta(0)

        date_fin = self.date_depart
        if date_fin is None:
            date_fin = self.date_pointage
            if self.heure_depart < self.heure_arrivee:
                date_fin += timedelta(days=1)

        debut = datetime.combine(self.date_pointage, self.heure_arrivee)
        fin = datetime.combine(date_fin, self.heure_depart)
        if fin <= debut:
            return timedelta(0)

        total = timedelta(0)
        jour = self.date_pointage
        while jour <= date_fin:
            if JourFerie.est_ferie(jour):
                debut_jour = datetime.combine(jour, time.min)
                fin_jour = debut_jour + timedelta(days=1)
                intersection_debut = max(debut, debut_jour)
                intersection_fin = min(fin, fin_jour)
                if intersection_fin > intersection_debut:
                    total += intersection_fin - intersection_debut
            jour += timedelta(days=1)

        return total

    def get_heures_supplementaires(self) -> timedelta:
        if self.heures_supplementaires is not None:
            return self.heures_supplementaires
        self.calculer_heures_supplementaires()
        return self.heures_supplementaires

    def save(self, *args, **kwargs):
        if self.periode != 'nuit':
            self.calculer_retard()
        self.calculer_heures_travaillees()
        self.calculer_heures_supplementaires()

        # Si l'autorisation employé a été retirée, une validation antérieure
        # ne doit pas rester incohérente sur un pointage que l'on recalcule.
        if self.employe_id and not self.employe.heures_supplementaires_autorisees:
            self.heures_supplementaires_autorisees = False
            self.heures_supplementaires_autorisees_par = None
            self.date_autorisation_heures_supplementaires = None
            self.motif_autorisation_heures_supplementaires = ''

        if self.periode == 'nuit':
            self.statut = 'present' if self.heure_arrivee else 'absent'
        else:
            if not self.heure_arrivee:
                if self.statut == 'present':
                    self.statut = 'absent'
            # Seuil fixe de 5 min, indépendant de Site.tolerance_minutes (qui
            # règle la fenêtre de scan). À trancher avec le RH s'il faut les
            # aligner — question ouverte de l'audit du 14/12/2026.
            elif self.retard and self.retard > SEUIL_STATUT_RETARD:
                self.statut = 'retard'
            else:
                self.statut = 'present'

        super().save(*args, **kwargs)

    def enregistrer_entree(self, heure_arrivee: time, site: Site = None):
        self.heure_arrivee = heure_arrivee
        if site:
            self.site = site
        self.save()

    def enregistrer_sortie(self, heure_depart: time):
        self.heure_depart = heure_depart
        self.save()

    def est_complet(self) -> bool:
        return bool(self.heure_arrivee and self.heure_depart)

    def get_retard_minutes(self) -> int:
        if self.periode == 'nuit':
            return 0
        return int(self.retard.total_seconds() // 60) if self.retard else 0

    class Meta:
        unique_together = ['employe', 'date_pointage', 'periode']
        ordering        = ['-date_pointage', 'periode', 'employe']
        verbose_name    = "Pointage"
        verbose_name_plural = "Pointages"
        indexes = [
            models.Index(fields=['date_pointage']),
            models.Index(fields=['employe', 'date_pointage']),
            models.Index(fields=['statut', 'date_pointage']),
            models.Index(fields=['site', 'date_pointage']),
            models.Index(fields=['type_journee']),
            models.Index(fields=['employe', 'periode', 'type_journee', 'heure_depart']),
            models.Index(fields=['date_pointage', 'periode', 'retard']),
            models.Index(fields=['date_pointage', 'heure_arrivee']),
            models.Index(fields=['date_pointage', 'heure_depart']),
        ]


class PointageAudit(models.Model):
    """Journal immuable des créations, corrections et suppressions de pointages."""
    ACTION_CREATE = 'create'
    ACTION_UPDATE = 'update'
    ACTION_DELETE = 'delete'
    ACTION_CHOICES = (
        (ACTION_CREATE, 'Création'),
        (ACTION_UPDATE, 'Modification'),
        (ACTION_DELETE, 'Suppression'),
    )

    pointage = models.ForeignKey(
        Pointage, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='audit_entries',
    )
    administrateur = models.ForeignKey(
        'CustomUser', on_delete=models.SET_NULL, null=True, blank=True,
        related_name='pointages_audites', db_constraint=False,
    )
    action = models.CharField(max_length=10, choices=ACTION_CHOICES)
    avant = models.JSONField(default=dict, blank=True)
    apres = models.JSONField(default=dict, blank=True)
    motif = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def save(self, *args, **kwargs):
        # Une entrée d'audit peut être créée par le code métier, mais jamais
        # réécrite ensuite. Les permissions admin seules ne suffisent pas :
        # elles ne protègent pas les appels ORM hors interface d'administration.
        if self.pk:
            raise ValueError("PointageAudit est immuable et ne peut pas être modifié.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError("PointageAudit est immuable et ne peut pas être supprimé.")

    class Meta:
        ordering = ['-created_at']
        verbose_name = 'Audit de pointage'
        verbose_name_plural = 'Audits de pointage'
        indexes = [
            models.Index(fields=['pointage', 'created_at']),
            models.Index(fields=['administrateur', 'created_at']),
        ]


class Scan(models.Model):
    TYPE_SCAN = [
        ('entree_matin',       'Entrée matin'),
        ('sortie_matin',       'Sortie matin'),
        ('entree_apres_midi',  'Entrée après-midi'),
        ('sortie_apres_midi',  'Sortie après-midi'),
        ('debut_garde',        'Début garde (nuit)'),
        ('fin_garde',          'Fin garde (nuit)'),
    ]

    employe   = models.ForeignKey(Employe, on_delete=models.PROTECT, related_name='scans')
    site      = models.ForeignKey(Site, on_delete=models.PROTECT, related_name='scans')
    timestamp = models.DateTimeField()
    type_scan = models.CharField(max_length=20, choices=TYPE_SCAN, null=True, blank=True)
    pointage  = models.ForeignKey(Pointage, on_delete=models.SET_NULL, null=True, blank=True, related_name='scans')
    actif     = models.BooleanField(default=True)
    # UUID généré par le client pour rendre les retransmissions offline idempotentes.
    client_event_id = models.UUIDField(null=True, blank=True, unique=True, editable=False, db_index=True)

    def __str__(self):
        return f"Scan {self.employe} - {self.get_type_scan_display()} - {self.get_timestamp_local().strftime('%H:%M')}"

    def get_timestamp_local(self) -> datetime:
        return timezone.localtime(self.timestamp)

    def get_type_scan_display(self):
        return dict(self.TYPE_SCAN).get(self.type_scan, self.type_scan or "Inconnu")

    def get_details(self) -> dict:
        return {
            'id':                  self.id,
            'employe': {
                'id':          self.employe.id,
                'nom_complet': self.employe.get_nom_complet(),
                'matricule':   self.employe.matricule,
            },
            'site':              self.site.nom if self.site else None,
            'type_scan':         self.type_scan,
            'type_scan_display': self.get_type_scan_display(),
            'timestamp':         self.timestamp.isoformat(),
            'timestamp_local':   self.get_timestamp_local().isoformat(),
            'pointage_id':       self.pointage.id if self.pointage else None,
            'actif':             self.actif,
        }

    class Meta:
        ordering = ['-timestamp']
        verbose_name = "Scan"
        verbose_name_plural = "Scans"
        indexes = [
            models.Index(fields=['timestamp']),
            models.Index(fields=['employe', 'timestamp']),
            models.Index(fields=['type_scan', 'timestamp']),
        ]


class CustomUser(AbstractUser):
    ROLE_CHOICES = (
        ('admin', 'Administrateur'),
        ('user',  'Utilisateur'),
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='user')

    def save(self, *args, **kwargs):
        self.is_staff = (self.role == 'admin') or self.is_superuser
        super().save(*args, **kwargs)

    class Meta:
        verbose_name        = 'Utilisateur'
        verbose_name_plural = 'Utilisateurs'


class DemandeModification(models.Model):
    TYPE_CHOICES = (
        ('create', 'Création'),
        ('update', 'Modification'),
        ('delete', 'Suppression'),
    )
    CIBLE_CHOICES = (
        ('employe', 'Employé'),
        ('site',    'Site'),
        ('poste',   'Poste'),
    )
    STATUT_CHOICES = (
        ('en_attente', 'En attente'),
        ('approuvee',  'Approuvée'),
        ('refusee',    'Refusée'),
    )

    demandeur       = models.ForeignKey(CustomUser, on_delete=models.CASCADE, related_name='demandes')
    type_action     = models.CharField(max_length=10,  choices=TYPE_CHOICES)
    cible           = models.CharField(max_length=20,  choices=CIBLE_CHOICES)
    cible_id        = models.IntegerField(null=True, blank=True)
    donnees         = models.JSONField(default=dict)
    statut          = models.CharField(max_length=20,  choices=STATUT_CHOICES, default='en_attente')
    commentaire     = models.TextField(blank=True)
    date_creation   = models.DateTimeField(auto_now_add=True)
    date_traitement = models.DateTimeField(null=True, blank=True)
    traitee_par     = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL,
        null=True, blank=True, related_name='demandes_traitees'
    )

    def __str__(self):
        return f"{self.get_type_action_display()} {self.get_cible_display()} — {self.demandeur} ({self.get_statut_display()})"

    class Meta:
        ordering        = ['-date_creation']
        verbose_name    = "Demande de modification"
        verbose_name_plural = "Demandes de modification"


class AnomaliePointage(models.Model):
    TYPE_INVALID_QR             = 'invalid_qr'
    TYPE_DUPLICATE_SCAN         = 'duplicate_scan'
    TYPE_OUTSIDE_HOURS          = 'outside_hours'
    TYPE_DURING_BREAK           = 'during_break'
    TYPE_DAY_COMPLETE           = 'day_complete'
    TYPE_MISSING_MORNING_EXIT   = 'missing_morning_exit'
    TYPE_TRANSITION_IMPOSSIBLE  = 'transition_impossible'
    TYPE_INVALID_STATE          = 'invalid_state'
    TYPE_EMPLOYE_INACTIF        = 'employe_inactif'
    TYPE_SITE_INVALIDE          = 'site_invalide'
    TYPE_HORS_PLAGE_GLOBALE     = 'hors_plage_globale'
    TYPE_GARDE_MULTIPLE_NON_SUPPORTEE = 'garde_multiple_non_supportee'
    TYPE_DEPART_ANTICIPE        = 'depart_anticipe'
    TYPE_SORTIE_MANQUANTE       = 'sortie_manquante'

    TYPE_CHOICES = (
        (TYPE_INVALID_QR,            'QR invalide'),
        (TYPE_EMPLOYE_INACTIF,       'Employé inactif'),
        (TYPE_SITE_INVALIDE,         'Site invalide'),
        (TYPE_HORS_PLAGE_GLOBALE,    'Hors plage horaire globale'),
        (TYPE_DUPLICATE_SCAN,        'Double scan'),
        (TYPE_OUTSIDE_HOURS,         'Hors horaires du site'),
        (TYPE_DURING_BREAK,          'Scan pendant la pause'),
        (TYPE_DAY_COMPLETE,          'Journée déjà terminée'),
        (TYPE_MISSING_MORNING_EXIT,  'Sortie matin manquante'),
        (TYPE_TRANSITION_IMPOSSIBLE, 'Transition impossible'),
        (TYPE_INVALID_STATE,         'État invalide'),
        # Couvre plusieurs refus de garde (non planifiée, précédente non
        # clôturée, deuxième garde du jour) : le détail est dans contexte['code_precis'].
        (TYPE_GARDE_MULTIPLE_NON_SUPPORTEE, 'Garde refusée'),
        (TYPE_DEPART_ANTICIPE,       'Départ anticipé'),
        (TYPE_SORTIE_MANQUANTE,      'Sortie non pointée'),
    )

    GRAVITE_PAR_TYPE = {
        TYPE_INVALID_QR:            'critique',
        TYPE_EMPLOYE_INACTIF:       'critique',
        TYPE_SITE_INVALIDE:         'critique',
        TYPE_INVALID_STATE:         'critique',
        TYPE_HORS_PLAGE_GLOBALE:    'warning',
        TYPE_OUTSIDE_HOURS:         'warning',
        TYPE_DURING_BREAK:          'warning',
        TYPE_MISSING_MORNING_EXIT:  'warning',
        TYPE_TRANSITION_IMPOSSIBLE: 'warning',
        TYPE_GARDE_MULTIPLE_NON_SUPPORTEE: 'warning',
        TYPE_DEPART_ANTICIPE:       'warning',
        TYPE_SORTIE_MANQUANTE:      'warning',
        TYPE_DAY_COMPLETE:          'info',
        TYPE_DUPLICATE_SCAN:        'info',
    }
    GRAVITE_CHOICES = (
        ('info',     'Info'),
        ('warning',  'Avertissement'),
        ('critique', 'Critique'),
    )

    STATUT_OUVERTE  = 'ouverte'
    STATUT_TRAITEE  = 'traitee'
    STATUT_CLOTUREE = 'cloturee'
    STATUT_CHOICES = (
        (STATUT_OUVERTE,  'Ouverte'),
        (STATUT_TRAITEE,  'Traitée'),
        (STATUT_CLOTUREE, 'Clôturée'),
    )

    type             = models.CharField(max_length=30, choices=TYPE_CHOICES)
    employe          = models.ForeignKey(
        Employe, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='anomalies'
    )
    matricule_scanne = models.CharField(
        max_length=50, blank=True,
        help_text="Matricule brut du QR scanné, conservé même si l'employé "
                   "n'a pas pu être identifié (ex: QR invalide)."
    )
    site             = models.ForeignKey(
        Site, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='anomalies'
    )
    date_pointage    = models.DateField(null=True, blank=True)
    message          = models.TextField()
    contexte         = models.JSONField(default=dict, blank=True)
    statut           = models.CharField(
        max_length=10, choices=STATUT_CHOICES, default=STATUT_OUVERTE
    )
    cloturee_par     = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='anomalies_cloturees', db_constraint=False
    )
    date_cloture     = models.DateTimeField(null=True, blank=True)
    created_at       = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        qui = self.employe.get_nom_complet() if self.employe else (self.matricule_scanne or '?')
        return f"{self.get_type_display()} — {qui} ({self.get_statut_display()})"

    @property
    def gravite(self) -> str:
        return self.GRAVITE_PAR_TYPE.get(self.type, 'info')

    def get_gravite_display(self) -> str:
        return dict(self.GRAVITE_CHOICES).get(self.gravite, self.gravite)

    class Meta:
        ordering        = ['-created_at']
        verbose_name    = "Anomalie de pointage"
        verbose_name_plural = "Anomalies de pointage"
        indexes = [
            models.Index(fields=['statut', 'created_at']),
            models.Index(fields=['type', 'created_at']),
            models.Index(fields=['employe', 'date_pointage']),
        ]


class AnomalieTraitement(models.Model):
    ACTION_CORRECTION    = 'correction'
    ACTION_JUSTIFICATION = 'justification'
    ACTION_REJET          = 'rejet'
    TYPE_ACTION_CHOICES = [
        (ACTION_CORRECTION,    'Correction du pointage'),
        (ACTION_JUSTIFICATION, 'Justification'),
        (ACTION_REJET,         'Rejet'),
    ]
    type_action = models.CharField(
        max_length=20,
        choices=TYPE_ACTION_CHOICES,
        default=ACTION_CORRECTION,
        verbose_name="Type d'action"
    )
    anomalie        = models.OneToOneField(
        AnomaliePointage, on_delete=models.CASCADE, related_name='traitement'
    )
    administrateur  = models.ForeignKey(
        CustomUser, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='anomalies_traitees', db_constraint=False
    )
    date_traitement = models.DateTimeField(auto_now=True)
    commentaire     = models.TextField(blank=True)
    pointage_concerne = models.ForeignKey(
        Pointage, on_delete=models.SET_NULL, null=True, blank=True,
        related_name='corrections_anomalies'
    )
    corrections     = models.JSONField(default=list, blank=True)

    def __str__(self):
        return f"Traitement de {self.anomalie} par {self.administrateur or '—'}"

    class Meta:
        ordering        = ['-date_traitement']
        verbose_name    = "Traitement d'anomalie"
        verbose_name_plural = "Traitements d'anomalies"
