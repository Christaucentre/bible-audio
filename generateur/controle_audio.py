#!/usr/bin/env python3
"""
Contrôle audio des fichiers réellement présents dans R2 (lecture seule) :
  - reconnaissance vocale indépendante (Whisper, faster-whisper) comparée au texte lu : taux d'erreur de mots ;
  - niveau sonore moyen et crête, débit binaire, durée totale ;
  - extraits encodés en base64 dans le journal (premiers fichiers de chaque voix), pour écoute hors de GitHub.
Aucun fichier n'est écrit dans R2.
"""
import argparse, base64, json, os, re, subprocess, sys, tempfile, unicodedata
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import generer as G

LANGUE_WHISPER = {'en': 'en', 'es': 'es', 'pt': 'pt', 'de': 'de', 'it': 'it'}


def norm(t):
    t = unicodedata.normalize('NFKC', t).lower().replace('ß', 'ss')
    t = re.sub(r"[’'`´]", ' ', t)
    t = ''.join(c for c in unicodedata.normalize('NFD', t) if unicodedata.category(c) != 'Mn')
    return re.sub(r'[^\w\s]', ' ', t).split()


def distance(a, b):
    d = list(range(len(b) + 1))
    for i in range(1, len(a) + 1):
        p, d[0] = d[0], i
        for j in range(1, len(b) + 1):
            p, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, p + (a[i - 1] != b[j - 1]))
    return d[len(b)]


def niveau(f):
    r = subprocess.run(['ffmpeg', '-hide_banner', '-i', f, '-af', 'volumedetect', '-f', 'null', '-'], capture_output=True, text=True).stderr
    moy = re.search(r'mean_volume: (-?[\d.]+)', r); cre = re.search(r'max_volume: (-?[\d.]+)', r)
    return float(moy.group(1)), float(cre.group(1))


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--langue', required=True); a.add_argument('--livres', default='OBA'); a.add_argument('--extraits', type=int, default=4)
    o = a.parse_args()
    from faster_whisper import WhisperModel
    import numpy as np
    modele = WhisperModel('medium', device='cpu', compute_type='int8')
    s3 = G.client_r2(); b = G.CFG['r2']['compartiment']; tmp = tempfile.mkdtemp()
    for l in o.langue.split(','):
        c = G.langue_cfg(l); p = G.prefixe(l, c)
        for livre in [x for x in G.textes(c) if x['code'] in o.livres.split(',')]:
            for v in c['voix']:
                fichiers, refs, objets = [], [], G.lister(s3, f"{p}/{livre['code']}/")
                for n, ps in G.passages(c, livre):
                    for num, texte in ps:
                        cle = f"{p}/{livre['code']}/{n}/{num}-{v['id']}.m4a"
                        if cle not in objets: print(f'MANQUANT {cle}'); continue
                        f = os.path.join(tmp, cle.replace('/', '_')); s3.download_file(b, cle, f); fichiers.append((cle, f)); refs.append(texte)
                liste = os.path.join(tmp, 'liste.txt')
                open(liste, 'w').write(''.join(f"file '{f}'\n" for _, f in fichiers))
                tout = os.path.join(tmp, f'{l}-{v["id"]}.wav')
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'concat', '-safe', '0', '-i', liste, '-ac', '1', '-ar', '16000', tout], check=True)
                pcm = subprocess.run(['ffmpeg', '-loglevel', 'error', '-i', tout, '-f', 's16le', '-'], capture_output=True, check=True).stdout
                audio = np.frombuffer(pcm, np.int16).astype(np.float32) / 32768
                segs, _ = modele.transcribe(audio, language=LANGUE_WHISPER[l], beam_size=5, condition_on_previous_text=False)
                hyp = ' '.join(s.text for s in segs)
                r, h = norm(' '.join(refs)), norm(hyp)
                wer = 100 * distance(r, h) / len(r)
                moy, cre = niveau(tout)
                octets = sum(objets[k] for k, _ in fichiers); duree = len(audio) / 16000
                print(f"RESULTAT {json.dumps({'langue': l, 'voix': v['id'], 'livre': livre['code'], 'fichiers': len(fichiers), 'wer': round(wer, 1), 'niveau_db': moy, 'crete_db': cre, 'duree_s': round(duree, 1), 'octets': octets, 'kbit_s': round(octets * 8 / duree / 1000, 1)}, ensure_ascii=False)}")
                print(f"TRANSCRIPTION {l}/{v['id']}: {hyp[:600]}")
                for cle, f in fichiers[:o.extraits]:
                    print(f'EXTRAIT-DEBUT {cle}')
                    d = base64.b64encode(open(f, 'rb').read()).decode()
                    for i in range(0, len(d), 4000): print('EXTRAIT ' + d[i:i + 4000])
                    print(f'EXTRAIT-FIN {cle}')
    print(f'Opérations R2 (lecture seule) : {json.dumps(G.COMPTEUR)}')


if __name__ == '__main__':
    main()
