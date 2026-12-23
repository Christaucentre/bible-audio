#!/usr/bin/env python3
"""
Bible audio de Christ au Centre : génération des voix enregistrées en anglais, espagnol, portugais,
allemand et italien, et envoi vers Cloudflare R2 (compartiment christaucentre-audio-international, juridiction UE).

Garde-fous :
  - le français n'est jamais traité : toute clé commençant par « fr/ » est refusée ;
  - aucun fichier audio n'est supprimé ni remplacé (une clé déjà présente est laissée telle quelle) ;
    seuls les fichiers de durées (JSON) d'un livre sont réécrits ;
  - plafond de stockage : le travail s'arrête avant que le compartiment dépasse le plafond fixé ;
  - plafond d'écritures par travail et budget de minutes (arrêt propre, reprise au lancement suivant) ;
  - texte lu = texte des Bibles du site (textes/*.json), jamais modifié ; les règles de lecture
    (config/voix.json) ne changent que la prononciation.

Modes :
  plan       découpe le travail en tâches de moins de --budget-minutes (une voix, quelques livres)
  generer    génère et envoie une tâche (--langue, --voix, --livres)
  indexer    assemble l'index des durées des livres terminés (les deux voix)
  verifier   contrôle les fichiers attendus et mesure le stockage total du compartiment
  remplacer  régénère et remplace des fichiers audio précis (--cles), avec la confirmation REMPLACER ; jamais en français
  connexion  vérifie l'accès au compartiment : lecture de la liste et écriture d'un petit fichier témoin (_controle/connexion.json)
"""
import argparse, hashlib, json, os, re, subprocess, sys, tempfile, time, urllib.request, wave
from concurrent.futures import ThreadPoolExecutor

RACINE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = json.load(open(os.path.join(RACINE, 'config/voix.json'), encoding='utf-8'))
COMPTEUR = {'ecritures': 0, 'listes': 0, 'lectures': 0}


def debit(c):
    return c.get('debit', CFG['audio']['debit'])


def octets_par_caractere(c):
    """Par voix : mesure à 28 kbit/s (marge 5 %), proportionnelle au débit de la langue."""
    return c['octets_par_caractere_28k'] * int(debit(c).rstrip('k')) / 28


def args():
    a = argparse.ArgumentParser(description='Bible audio : cinq langues')
    a.add_argument('--mode', choices=['plan', 'generer', 'indexer', 'verifier', 'connexion', 'remplacer'], required=True)
    a.add_argument('--langue', default='')
    a.add_argument('--voix', default='', help='identifiant de la voix (mode generer)')
    a.add_argument('--livres', default='tout', help='codes séparés par des virgules, ou « tout »')
    a.add_argument('--budget-minutes', type=float, default=270)
    a.add_argument('--envoyer', action='store_true', help='envoyer vers R2 (sinon essai local)')
    a.add_argument('--cles', default='', help='mode remplacer : clés R2 séparées par des virgules')
    a.add_argument('--sortie', default=os.path.join(tempfile.gettempdir(), 'bible-audio'))
    return a.parse_args()


# ---------- R2 ----------
def client_r2():
    manquants = [n for n in ('CLOUDFLARE_ACCOUNT_ID', 'R2_ACCESS_KEY_ID', 'R2_SECRET_ACCESS_KEY') if not os.environ.get(n, '').strip()]
    if manquants:
        raise SystemExit('Secret(s) absent(s) ou vide(s) dans l’environnement GitHub « audio » : ' + ', '.join(manquants)
                         + '. Vérifier le nom exact dans Settings › Environments › audio › Environment secrets.')
    compte = os.environ['CLOUDFLARE_ACCOUNT_ID'].strip()
    import boto3
    from botocore.config import Config
    return boto3.client('s3', endpoint_url=f'https://{compte}.eu.r2.cloudflarestorage.com',  # juridiction UE obligatoire
                        aws_access_key_id=os.environ['R2_ACCESS_KEY_ID'], aws_secret_access_key=os.environ['R2_SECRET_ACCESS_KEY'],
                        region_name='auto', config=Config(retries={'max_attempts': 5, 'mode': 'standard'}))


def lister(s3, prefixe):
    objets = {}
    for page in s3.get_paginator('list_objects_v2').paginate(Bucket=CFG['r2']['compartiment'], Prefix=prefixe):
        COMPTEUR['listes'] += 1
        objets.update({o['Key']: o['Size'] for o in page.get('Contents', [])})
    return objets


def stockage_total(s3):
    """Stockage du compte pris en compte pour la gratuité : ce compartiment + les autres (valeur fixée dans la configuration)."""
    return sum(lister(s3, '').values()) + CFG['r2'].get('stockage_autres_compartiments_octets', 0)


def ecrire(s3, cle, corps=None, fichier=None, type_='application/json', cache='public, max-age=3600'):
    if cle.startswith('fr/'): raise SystemExit(f'Refus : la Bible française n’est jamais modifiée ({cle}).')
    if COMPTEUR['ecritures'] >= CFG['r2']['plafond_ecritures_par_travail']: raise SystemExit('Plafond d’écritures atteint.')
    COMPTEUR['ecritures'] += 1
    b = CFG['r2']['compartiment']
    if fichier: s3.upload_file(fichier, b, cle, ExtraArgs={'ContentType': type_, 'CacheControl': cache})
    else: s3.put_object(Bucket=b, Key=cle, Body=corps, ContentType=type_, CacheControl=cache)


def lire_json(s3, cle):
    try:
        COMPTEUR['lectures'] += 1
        return json.loads(s3.get_object(Bucket=CFG['r2']['compartiment'], Key=cle)['Body'].read())
    except s3.exceptions.NoSuchKey:
        return None


# ---------- Textes ----------
def langue_cfg(l):
    if l == 'fr' or l not in CFG['langues']: raise SystemExit(f'Langue refusée : {l!r} (le français n’est jamais traité ici).')
    return CFG['langues'][l]


def textes(c):
    return json.load(open(os.path.join(RACINE, c['textes']), encoding='utf-8'))['livres']


def nom_lu(c, livre):
    """Nom du livre pour l'annonce : « 1 Samuel » → « First Samuel », « 1. Mose » → « Erstes Buch Mose »."""
    m = re.match(r'^(\d)\.?\s+(.*)$', livre['nom'])
    if not m: return livre['nom']
    genre = 'f' if livre['code'] in CFG['livres_nt_lettres'] else 'm'
    return f"{c['ordinaux'][genre][int(m.group(1)) - 1]} {m.group(2)}"


def lecture(c, texte):
    for motif, rempl in c['regles_lecture']: texte = re.sub(motif, rempl, texte)
    return texte


def passages(c, livre):
    for n, ch in livre['chapitres'].items():
        yield n, [(0, c['annonce'].format(livre=nom_lu(c, livre), n=n))] + [(v, t) for v, t in ch['versets']]


def prefixe(l, c):
    return f"{l}/{c['edition']}"


# ---------- Synthèse ----------
def telecharger(url, dest, sha):
    if not os.path.exists(dest):
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        urllib.request.urlretrieve(url, dest + '.part'); os.replace(dest + '.part', dest)
    h = hashlib.sha256(open(dest, 'rb').read()).hexdigest()
    if h != sha: raise SystemExit(f'Empreinte refusée pour {os.path.basename(dest)} : {h}')
    return dest


class Moteur:
    def __init__(self, v, dossier):
        self.v = v
        if v['moteur'] == 'piper':
            from piper import PiperVoice
            m = telecharger(v['url'] + '.onnx?download=true', os.path.join(dossier, v['modele'] + '.onnx'), v['sha256'])
            telecharger(v['url'] + '.onnx.json?download=true', m + '.json', v['sha256_config'])
            self.voix = PiperVoice.load(m)
        else:
            from kokoro_onnx import Kokoro
            k = CFG['kokoro']
            self.voix = Kokoro(telecharger(k['modele'], os.path.join(dossier, 'kokoro-v1.0.onnx'), k['sha256']),
                               telecharger(k['voix'], os.path.join(dossier, 'voices-v1.0.bin'), k['sha256_voix']))

    def wav(self, texte, chemin):
        if not re.search(r'\w', texte):  # verset vide dans l'édition (verset omis) : 0,3 s de silence, pour que chaque clé existe
            with wave.open(chemin, 'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(22050); w.writeframes(b'\x00\x00' * 6615)
            return 0.3
        if self.v['moteur'] == 'piper':
            with wave.open(chemin, 'wb') as w: self.voix.synthesize_wav(texte, w)
        else:
            import numpy as np
            audio, sr = self.voix.create(texte, voice=self.v['voix_kokoro'], speed=1.0, lang=self.v['langue_kokoro'])
            with wave.open(chemin, 'wb') as w:
                w.setnchannels(1); w.setsampwidth(2); w.setframerate(sr)
                w.writeframes((np.clip(audio, -1, 1) * 32767).astype('<i2').tobytes())
        with wave.open(chemin) as w: return round(w.getnframes() / w.getframerate(), 2)


def encoder(src, dst, gain, debit_):
    a = CFG['audio']
    filtre = f'volume={gain}dB,alimiter=limit=0.95:level=false' if gain else 'anull'
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', src, '-af', filtre, '-ac', '1', '-c:a', a['codec'], '-b:a', debit_,
                    '-movflags', '+faststart', dst], check=True)


# ---------- Modes ----------
def plan(o):
    """Tâches : une voix, des livres entiers, moins de budget-minutes chacune (estimation mesurée)."""
    taches = []
    for l in (o.langue.split(',') if o.langue else CFG['langues']):
        c = langue_cfg(l)
        for v in c['voix']:
            groupe, minutes = [], 0.0
            for livre in textes(c):
                if o.livres != 'tout' and livre['code'] not in o.livres.split(','): continue
                car = sum(len(t) for _, ps in passages(c, livre) for _, t in ps)
                m = car * v['secondes_par_caractere'] / 60 * 1.15 + 1  # marge 15 % + encodage
                if groupe and minutes + m > o.budget_minutes:
                    taches.append({'langue': l, 'voix': v['id'], 'livres': ','.join(groupe), 'minutes': round(minutes)}); groupe, minutes = [], 0.0
                groupe.append(livre['code']); minutes += m
            if groupe: taches.append({'langue': l, 'voix': v['id'], 'livres': ','.join(groupe), 'minutes': round(minutes)})
    print(json.dumps(taches, ensure_ascii=False))
    print(f'{len(taches)} tâches, {round(sum(t["minutes"] for t in taches))} minutes estimées', file=sys.stderr)
    if o.envoyer:  # contrôle global avant de lancer des tâches en parallèle
        s3 = client_r2(); total = stockage_total(s3)
        presents = set(lister(s3, ''))  # fichiers déjà dans le compartiment : jamais refaits, donc hors prévision
        prevu = 0
        for t in taches:
            c = langue_cfg(t['langue']); codes = t['livres'].split(','); p = prefixe(t['langue'], c)
            for livre in textes(c):
                if livre['code'] not in codes: continue
                for n, ps in passages(c, livre):
                    for num, x in ps:
                        if f"{p}/{livre['code']}/{n}/{num}-{t['voix']}.{CFG['audio']['extension']}" not in presents:
                            prevu += len(x) * octets_par_caractere(c)
        print(f'Stockage actuel {total / 1e9:.3f} Go + prévision maximale des fichiers manquants {prevu / 1e9:.3f} Go ; plafond {CFG["r2"]["plafond_octets"] / 1e9:.1f} Go', file=sys.stderr)
        if total + prevu > CFG['r2']['plafond_octets']: raise SystemExit('Refus : le plafond de stockage gratuit serait dépassé ; lancer moins de langues à la fois.')


def generer(o):
    c = langue_cfg(o.langue)
    v = next((x for x in c['voix'] if x['id'] == o.voix), None)
    if not v: raise SystemExit(f'Voix inconnue : {o.voix}')
    livres = [x for x in textes(c) if o.livres == 'tout' or x['code'] in o.livres.split(',')]
    a, p = CFG['audio'], prefixe(o.langue, c)
    s3 = client_r2() if o.envoyer else None
    if s3:
        total = stockage_total(s3)
        car = sum(len(t) for x in livres for _, ps in passages(c, x) for _, t in ps)
        attendus = sum(len(ps) for x in livres for _, ps in passages(c, x))
        codes = {x['code'] for x in livres}
        presents = sum(1 for k in lister(s3, p + '/') if k.endswith(f"-{v['id']}.m4a") and k.split('/')[2] in codes)
        prevu = car * octets_par_caractere(c) * (1 - presents / attendus)
        print(f'Stockage du compartiment : {total / 1e9:.3f} Go ; prévu pour cette tâche : {prevu / 1e9:.3f} Go ; plafond : {CFG["r2"]["plafond_octets"] / 1e9:.1f} Go')
        if total + prevu > CFG['r2']['plafond_octets']: raise SystemExit('Refus : le plafond de stockage gratuit serait dépassé.')
    moteur = Moteur(v, os.path.join(o.sortie, 'modeles'))
    pool = ThreadPoolExecutor(max_workers=4) if s3 else None
    debut, envoyes, arret = time.time(), 0, False
    for livre in livres:
        deja = lister(s3, f"{p}/{livre['code']}/") if s3 else {}
        cle_durees = f"{p}/{livre['code']}/durees-{v['id']}.json"
        durees = (lire_json(s3, cle_durees) if s3 and cle_durees in deja else None) or {}
        avant = dict(durees); nouvelles, envois = {}, []
        try:
            for n, ps in passages(c, livre):
                for num, texte in ps:
                    cle = f"{p}/{livre['code']}/{n}/{num}-{v['id']}.{a['extension']}"
                    if cle in deja: continue
                    if (time.time() - debut) / 60 > o.budget_minutes: arret = True; break
                    local = os.path.join(o.sortie, cle); os.makedirs(os.path.dirname(local), exist_ok=True)
                    d = moteur.wav(lecture(c, texte), local + '.wav')
                    encoder(local + '.wav', local, v['gain_db'], debit(c)); os.remove(local + '.wav')
                    if s3:
                        def envoyer(local=local, cle=cle):
                            ecrire(s3, cle, fichier=local, type_=a['type'], cache=a['cache']); os.remove(local)
                        envois.append((f'{n}:{num}', d, pool.submit(envoyer))); envoyes += 1
                    else:
                        nouvelles[f'{n}:{num}'] = d
                if arret: break
        finally:
            # les durées ne sont gardées que pour les fichiers réellement envoyés, même en cas d'arrêt sur erreur
            erreur = None
            for k, d, f in envois:
                try: f.result(); nouvelles[k] = d
                except BaseException as e: erreur = erreur or e
            durees = {**avant, **nouvelles}
            if s3 and nouvelles: ecrire(s3, cle_durees, corps=json.dumps(durees).encode())
            elif not s3 and nouvelles: json.dump(durees, open(os.path.join(o.sortie, p, livre['code'], f"durees-{v['id']}.json"), 'w'))
        if erreur: raise erreur
        print(f"{livre['code']} {'interrompu' if arret else 'terminé'} · {round((time.time() - debut) / 60, 1)} min", flush=True)
        if arret: print(f'Budget de {o.budget_minutes} min atteint : reprise au prochain lancement.'); break
    if pool: pool.shutdown()
    print(f'Fichiers envoyés : {envoyes} · durée : {round((time.time() - debut) / 60, 1)} min · opérations R2 : {json.dumps(COMPTEUR)}')
    json.dump({'langue': o.langue, 'voix': o.voix, 'livres': o.livres, 'envoyes': envoyes, 'operations': COMPTEUR, 'interrompu': arret},
              open(os.path.join(o.sortie, 'compte.json'), 'w'))


def mesurer(s3, cle):
    f = os.path.join(tempfile.gettempdir(), 'mesure.m4a')
    COMPTEUR['lectures'] += 1
    s3.download_file(CFG['r2']['compartiment'], cle, f)
    r = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', f], capture_output=True, text=True, check=True)
    return round(float(r.stdout.strip()), 2)


def indexer(o):
    """index.json d'un livre = durées des deux voix ; écrit seulement si tous les fichiers audio sont présents."""
    s3 = client_r2()
    for l in (o.langue.split(',') if o.langue else CFG['langues']):
        c = langue_cfg(l); p = prefixe(l, c); ids = [v['id'] for v in c['voix']]
        for livre in textes(c):
            if o.livres != 'tout' and livre['code'] not in o.livres.split(','): continue
            objets = lister(s3, f"{p}/{livre['code']}/")
            attendu = [(n, num, x) for n, ps in passages(c, livre) for num, _ in ps for x in ids]
            if any(f"{p}/{livre['code']}/{n}/{num}-{x}.m4a" not in objets for n, num, x in attendu):
                print(f'{l} {livre["code"]} : incomplet, index non écrit.'); continue
            d = {x: lire_json(s3, f"{p}/{livre['code']}/durees-{x}.json") or {} for x in ids}
            index = {'langue': l, 'edition': c['edition'], 'livre': livre['code'],
                     'voix': {v['id']: {'nom': v['nom'], 'genre': v['genre'], 'licence': v['licence']} for v in c['voix']}, 'chapitres': {}}
            manque = mesure = 0
            for n, num, x in attendu:
                ch = index['chapitres'].setdefault(n, {'annonce': {}, 'versets': {}})
                val = d[x].get(f'{n}:{num}')
                if val is None:  # durée perdue (tâche arrêtée en cours de livre) : mesurée sur le fichier de R2
                    try: val = mesurer(s3, f"{p}/{livre['code']}/{n}/{num}-{x}.m4a"); mesure += 1
                    except Exception: manque += 1; continue
                (ch['annonce'] if num == 0 else ch['versets'].setdefault(str(num), {}))[x] = val
            ecrire(s3, f"{p}/{livre['code']}/index.json", corps=json.dumps(index, ensure_ascii=False).encode())
            print(f'{l} {livre["code"]} : index écrit' + (f' ({mesure} durées mesurées sur R2)' if mesure else '') + (f' ({manque} durées manquantes)' if manque else '') + '.')
    print(f'Opérations R2 : {json.dumps(COMPTEUR)}')


def verifier(o):
    s3 = client_r2(); total = 0
    print('| Langue | Livre | Fichiers / attendus | Contrôle |\n|---|---|---|---|')
    for l in (o.langue.split(',') if o.langue else CFG['langues']):
        c = langue_cfg(l); p = prefixe(l, c); ids = [v['id'] for v in c['voix']]
        for livre in textes(c):
            if o.livres != 'tout' and livre['code'] not in o.livres.split(','): continue
            objets = lister(s3, f"{p}/{livre['code']}/")
            att = {f"{p}/{livre['code']}/{n}/{num}-{x}.m4a" for n, ps in passages(c, livre) for num, _ in ps for x in ids}
            pres = att & set(objets); petits = [k for k in pres if objets[k] < 600]  # un verset vide (0,3 s de silence) pèse environ 900 octets
            etat = 'conforme' if len(pres) == len(att) and not petits else ('à compléter' if pres else 'non commencé')
            if petits: etat += f' ({len(petits)} fichier(s) anormalement petit(s))'
            print(f"| {l} | {livre['code']} | {len(pres)} / {len(att)} | {etat} |")
    total = stockage_total(s3)
    print(f'\nStockage total du compartiment (toutes langues, français compris) : {total} octets ({total / 1e9:.3f} Go) ; '
          f'plafond fixé : {CFG["r2"]["plafond_octets"] / 1e9:.1f} Go ; offre gratuite R2 : 10 Go.')
    print(f'Opérations R2 de ce contrôle : {json.dumps(COMPTEUR)}')


def remplacer(o):
    """Remplacement ciblé, autorisé fichier par fichier : la clé doit exister et correspondre à un verset connu."""
    if os.environ.get('CONFIRMATION') != 'REMPLACER': raise SystemExit('Refus : confirmation « REMPLACER » absente.')
    cles = [k.strip() for k in o.cles.split(',') if k.strip()]
    if not cles or len(cles) > 60: raise SystemExit('Indiquer de 1 à 60 clés.')
    for cle in cles:  # contrôle de toutes les clés avant tout accès à R2
        if cle.startswith('fr/'): raise SystemExit(f'Refus : la Bible française n’est jamais modifiée ({cle}).')
        langue_cfg(cle.split('/')[0])
    s3 = client_r2(); a = CFG['audio']
    for cle in cles:
        m = re.fullmatch(r'([a-z]{2})/([a-z0-9]+)/([0-9A-Z]{3})/(\d+)/(\d+)-([a-z_]+)\.m4a', cle)
        if not m: raise SystemExit(f'Clé refusée : {cle}')
        l, ed, code, n, num, vid = m.groups(); c = langue_cfg(l)
        if ed != c['edition']: raise SystemExit(f'Édition inconnue : {cle}')
        v = next((x for x in c['voix'] if x['id'] == vid), None)
        livre = next((x for x in textes(c) if x['code'] == code), None)
        texte = dict(next((ps for ch, ps in passages(c, livre) if ch == n), [])).get(int(num)) if v and livre else None
        if texte is None: raise SystemExit(f'Verset inconnu : {cle}')
        objet = lister(s3, cle)
        if cle not in objet: raise SystemExit(f'Fichier absent, rien à remplacer : {cle}')
        if os.environ.get('SEULEMENT_PETITS') == 'oui' and objet[cle] >= 600:
            print(f'Ignoré (fichier normal de {objet[cle]} octets, non remplacé) : {cle}'); continue
        local = os.path.join(o.sortie, cle); os.makedirs(os.path.dirname(local), exist_ok=True)
        duree = Moteur(v, os.path.join(o.sortie, 'modeles')).wav(lecture(c, texte), local + '.wav')
        encoder(local + '.wav', local, v['gain_db'], debit(c))
        ecrire(s3, cle, fichier=local, type_=a['type'], cache=a['cache'])
        cle_d = f"{prefixe(l, c)}/{code}/durees-{vid}.json"
        d = lire_json(s3, cle_d) or {}; d[f'{n}:{num}'] = duree
        ecrire(s3, cle_d, corps=json.dumps(d).encode())
        print(f'Remplacé : {cle} ({duree} s), texte lu : {lecture(c, texte)[:160]}')
    print(f'Opérations R2 : {json.dumps(COMPTEUR)}')


def connexion(o):
    s3 = client_r2(); b = CFG['r2']['compartiment']
    objets = lister(s3, '')
    print(f'Compartiment {b} : accessible en lecture ({len(objets)} objet(s), {sum(objets.values())} octets).')
    temoin = {'controle': 'connexion', 'date': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'compartiment': b}
    ecrire(s3, '_controle/connexion.json', corps=json.dumps(temoin).encode(), cache='no-store')
    relu = lire_json(s3, '_controle/connexion.json')
    if relu != temoin: raise SystemExit('Échec : le fichier témoin relu ne correspond pas.')
    print('Écriture et relecture du fichier témoin _controle/connexion.json : réussies.')
    total = stockage_total(s3)
    print(f'Stockage compté pour la gratuité (ce compartiment + Bible française) : {total / 1e9:.3f} Go ; plafond : {CFG["r2"]["plafond_octets"] / 1e9:.1f} Go.')
    print(f'Opérations R2 : {json.dumps(COMPTEUR)}')


if __name__ == '__main__':
    o = args()
    {'plan': plan, 'generer': generer, 'indexer': indexer, 'verifier': verifier, 'connexion': connexion, 'remplacer': remplacer}[o.mode](o)
