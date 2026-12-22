# ToonMatic — Mise en ligne (site + backend + lien Whop)

Tout est prêt dans ce dossier. Il reste 4 mises en ligne à faire dans ton navigateur (aucun terminal). Compte ~20 minutes.

## 1. GitHub (le code)
1. Va sur **github.com** → bouton **+** en haut à droite → **New repository**
2. Nom : `toonmatic` — Public — **Create repository**
3. Clique **uploading an existing file** (ou glisse le contenu du dossier `toonmatic-deploy` dézippé directement dans la page)
4. Glisse-dépose **tout le contenu** du dossier (sans le dossier lui-même) → **Commit changes**

⚠️ Ne mets jamais ton fichier `.env` sur GitHub (il n'est pas dans ce pack).

## 2. Render (le serveur public)
1. Va sur **render.com** → **New +** → **Blueprint**
2. Connecte ton repo GitHub `toonmatic` → Render lit `render.yaml` tout seul → **Create Blueprint**
3. Render te demande des variables, remplis :
   - `PUBLIC_BASE_URL` : rien à faire, Render donne l'URL automatiquement au code
   - `SUPABASE_SERVICE_KEY` = Supabase → **Settings → API** → clé **service_role** (secret)
   - `WHOP_FR_URL` : déjà rempli (ton lien Whop)
   - `WHOP_EN_URL` = laisse vide
4. `TOKEN_SECRET` et `ADMIN_PASSWORD` sont **générés automatiquement** par Render (visibles ensuite dans **Environment**).
5. Attends le premier déploiement (2-3 min) → ouvre ton URL Render : le site ToonMatic doit s'afficher.

## 3. Webhook Whop (pour recevoir l'achat et envoyer la licence)
1. **whop.com** → ton dashboard → **Settings → Webhooks** → **Add webhook**
2. URL : `https://TON-URL-RENDER/webhook/whop`
3. Événements : coche **`payment.succeeded`** et **`refund.created`**
4. Copie le **secret** affiché → colle-le dans Render (**Environment** → `WHOP_WEBHOOK_SECRET`) → Render redéploie tout seul.

## 4. Emails aux acheteurs (Resend + domaine)
Sans ça, les licences partent dans un fichier local au lieu de l'email de l'acheteur.
1. Achète un domaine (ex : `toonmatic.fr`, ~10 €/an chez Namecheap ou Cloudflare)
2. **resend.com** → inscription → **Domains → Add Domain** → ajoute les 3 enregistrements DNS affichés chez ton registrar (page DNS du domaine) → **Verify**
3. Dans Render (**Environment**) :
   - `EMAIL_FROM` = `ToonMatic <support@toonmatic.fr>` (avec TON domaine)
   - `RESEND_API_KEY` = la clé API Resend
4. (Optionnel) Même domaine sur le site : Render → **Settings → Custom Domains** → ajoute le domaine → suis les DNS indiqués → mets `PUBLIC_BASE_URL=https://ton-domaine.fr`

## 5. Test complet
1. Ouvre ton URL Render → bouton d'achat → paie avec ta carte (29 €)
2. Tu dois recevoir sous ~1 minute un email **ToonMatic** avec ta clé de licence + le lien de téléchargement
3. Clique le lien → le zip doit se télécharger
4. Va dans **Whop → Payments** → rembourse-toi (le remboursement révoque la licence automatiquement)
5. Admin : `https://TON-URL-RENDER/admin` avec `ADMIN_USER` / `ADMIN_PASSWORD` (valeurs dans Render → Environment)

## 6. Finition
- **Bio Insta/TikTok** : mets ton URL (site Render ou domaine) dans le lien de profil
- **Page Whop (1 min)** : corrige « profesionnelles » → « professionnelles » et retire le prix barré inventé (36,25 €) s'il est encore là
- Render gratuit = le serveur dort après inactivité (redémarre en ~30 s au premier clic). Parfait pour démarrer.
