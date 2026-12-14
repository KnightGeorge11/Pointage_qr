# Pointage QR — Application Desktop (Python / Tkinter)

Poste fixe de pointage (accueil d'un site, par exemple) : un PC Windows avec
une webcam ou une douchette USB lit le QR code du badge de l'employé et
l'envoie au serveur Django. Même API que l'application mobile
`ScanMobileApp` (préfixe `/api/mobile/...`).

## Fonctionnement

1. **Premier lancement : URL du serveur.** Aucune adresse n'est fournie par
   défaut. Tant qu'aucune URL n'est enregistrée, la fenêtre
   **Paramètres serveur** s'ouvre d'office avant tout le reste ; saisissez
   l'adresse du serveur (ex. `http://192.168.x.y:8000`, voir
   `NETWORK_SETUP.md` à la racine). Elle reste modifiable ensuite via
   **⚙ Paramètres serveur** (écran de connexion ou accueil), sans
   reconstruire l'exécutable.
2. **Connexion opérateur.** L'opérateur se connecte avec son compte
   utilisateur habituel (`POST /api/mobile/auth/login/`). Ce compte identifie
   la personne qui tient le poste, jamais l'employé scanné. Le mot de passe
   n'est jamais stocké : seul le jeton renvoyé par le serveur l'est, dans le
   **Gestionnaire d'identifiants Windows** via la bibliothèque `keyring`
   (service `PointageQR-Desktop`). Si le trousseau est inutilisable (par
   exemple un exécutable construit sans backend `keyring`), la connexion
   échoue avec un message explicite au lieu de planter.
3. **Session.** Le jeton est unique par utilisateur : se déconnecter sur un
   autre appareil (mobile, autre poste) l'invalide ici aussi. Toute réponse
   HTTP 401 purge le jeton local, affiche « Session expirée, reconnectez-vous »
   et renvoie à l'écran de connexion. **Se déconnecter** (Paramètres) révoque
   le jeton côté serveur puis le purge localement, même hors réseau.
4. **Sélection du site** : liste `GET /api/mobile/sites/`, mise en cache
   5 minutes.
5. **Scanner** : webcam (détecteur QR d'OpenCV) ou douchette USB (saisie
   clavier terminée par Entrée), bascule Jour / Nuit. En mode Nuit, l'état de
   la garde est d'abord vérifié (`POST /api/mobile/scan/check-first/`) ; si
   une garde est en cours : « Terminer / Démarrer une nouvelle / Annuler ».
   Le scan est envoyé à `POST /api/mobile/scan/record/` avec
   `employee_qr` (contenu brut du QR, `EMPLOYE:matricule:token`), `site_id`,
   `mode`, `force_new` et un `client_event_id` (UUID v4) propre à chaque scan.
   **Pas de `captured_at`** : l'heure de pointage est celle du serveur.
6. **Pas de file hors ligne sur le poste fixe.** En cas de coupure ou de
   timeout, la requête est retentée automatiquement une fois, puis
   l'opérateur peut choisir « Réessayer ». Toutes ces tentatives réutilisent
   le même `client_event_id`, ce qui permet au serveur de ne pas enregistrer
   deux fois un scan dont la première requête était en fait arrivée.
7. **Historique** : journal du jour (`GET /api/mobile/pointages/today/`,
   filtres date et site, rafraîchi toutes les 30 s). Le bouton n'apparaît
   que pour un compte **staff**.

Réponses du serveur affichées : `success` (succès), `warning` (pointage
traité avec une remarque : doublon, hors plage, ...), `error` (refus,
HTTP 400 : `message` du serveur). Pour les erreurs DRF sans `message`, le
champ `detail` est affiché.

## Arborescence

```
desktop/
├── main.py                 # point d'entrée (python main.py)
├── app.py                  # fenêtre principale, navigation, session expirée
├── api_client.py           # client HTTP de l'API /api/mobile/...
├── storage.py              # préférences JSON + jeton dans keyring
├── utils.py                # couleurs, exécution non bloquante (threads)
├── screens/
│   ├── login.py            # connexion opérateur
│   ├── home.py             # accueil : statut API, site, horloge
│   ├── site_selection.py   # choix du site
│   ├── scan.py             # scan webcam / douchette USB, choix de garde
│   ├── history.py          # journal du jour (staff)
│   └── settings_dialog.py  # URL serveur, test de connexion, déconnexion
├── requirements.txt
├── build_exe.bat           # construction de PointageQR.exe (PyInstaller)
└── PointageQR.spec         # spécification PyInstaller
```

## Installation (développement)

```bash
pip install -r requirements.txt
python main.py
```

## Stockage local

- `~/.pointage_qr_desktop/settings.json` : URL du serveur, utilisateur
  connecté (nom affiché, `is_staff`), site sélectionné, source de scan
  (webcam/USB), cache des sites. **Jamais le jeton.**
- Jeton : Gestionnaire d'identifiants Windows (`keyring`). Un ancien jeton
  trouvé en clair dans `settings.json` est migré puis effacé du fichier.

## Construire l'exécutable Windows (.exe)

À faire **sur Windows** (pas de compilation croisée fiable) :

1. Installer Python 3.11+ (cocher « Add to PATH »).
2. Lancer `build_exe.bat` depuis le dossier `desktop`.
3. L'exécutable est produit dans `dist\PointageQR.exe` (fichier unique,
   sans installation de Python sur le poste final).

Le script exécute :

```bat
python -m pip install -r requirements.txt
python -m PyInstaller --noconfirm --onefile --windowed --name PointageQR --collect-all cv2 main.py
```

Après construction, vérifiez la connexion avec l'exécutable : si elle
affiche l'erreur « keyring indisponible », le backend Windows de `keyring`
n'a pas été embarqué.

## Notes

- Détection QR : `cv2.QRCodeDetector()` (pas de dépendance native `zbar`).
- Caméra inaccessible : vérifier qu'aucune autre application (Teams,
  Zoom, ...) ne l'utilise, ou basculer sur « Scanner USB ».
