// Aucune adresse serveur par défaut : elle doit être saisie dans l'écran
// « Configuration » au premier lancement (proposé automatiquement par
// l'écran de connexion tant qu'elle est vide), puis elle est conservée dans
// AsyncStorage. Une IP codée en dur ici partait dans chaque build et pointait
// silencieusement vers un mauvais serveur dès que l'adresse changeait.
export const DEFAULT_API_URL = '';
export const STORAGE_KEYS = {
  API_URL: 'api_url',
  API_TOKEN: 'api_token',
  CURRENT_USER: 'current_user',
  SELECTED_SITE: 'selected_site',
  CACHED_SITES: 'cached_sites',
  CACHED_SITES_TIMESTAMP: 'cached_sites_timestamp',
  PENDING_SCANS: 'pending_scans',
  REJECTED_SCANS: 'rejected_scans',
};
