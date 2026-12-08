"""
Serveur relais WebSocket pour PartyGame.
Tous les joueurs (hôte inclus) se connectent ici — aucun port forwarding requis.

Déploiement gratuit :
  Railway  : https://railway.app  (import ce dossier, buildpack Python)
  Render   : https://render.com   (Web Service, build: pip install -r requirements.txt)
  Fly.io   : https://fly.io

Variables d'environnement :
  PORT  — port d'écoute (défaut : 8765)

Protocole :
  Premier message (JSON texte) :
    {"action": "create", "code": "1234", "public": true, "host_name": "Hocem"}  ← hôte crée le lobby
    {"action": "join",   "code": "1234"}  ← client rejoint
    « public » (défaut : true) : false = partie accessible uniquement par code.

  Messages de contrôle (JSON texte, hôte uniquement, après le handshake) :
    {"type": "lobby_settings", "public": false}  ← change la visibilité du lobby

  Réponses serveur (JSON texte) :
    {"type": "id",               "id": N}      ← pair ID assigné (hôte = 1)
    {"type": "peer_connected",   "id": N}      ← nouveau joueur (envoyé à l'hôte)
    {"type": "peer_disconnected","id": N}      ← joueur parti
    {"type": "error",            "msg": "..."}

  Paquets de jeu (binaire) :
    [4 octets big-endian int32 : peer_id cible (0 = broadcast)] [payload]
    Le relais préfixe chaque paquet reçu avec [4 octets : peer_id source].

Routes HTTP (GET) :
  /lobbies → {"lobbies": [{code, host_name, players, max_players}]}
             parties publiques, non pleines et pas encore lancées
  /blindtest/tracks?count=N&category=ID → {"tracks": [{id, title, artist, preview}]}
  /blindtest/search?q=...    → {"results": [{id, title, artist}]}
    /blindtest/anime/tracks?count=N → {"tracks": [...], "answers": [...]}
"""

import asyncio
import json
import os
import random
import re
import struct
import unicodedata
import urllib.parse
import urllib.request
from http import HTTPStatus

import websockets
from websockets.asyncio.server import ServerConnection
from websockets.datastructures import Headers
from websockets.http11 import Request, Response

# code -> {"clients": {peer_id: ws}, "next_id": int, "public": bool,
#          "host_name": str, "started": bool, "created_at": float}
lobbies: dict = {}
MAX_PLAYERS = 4
HOST_NAME_MAX_LEN = 24


def open_lobbies() -> list:
    """Parties visibles dans l'accueil : publiques, avec de la place, en salle d'attente."""
    visible = [
        (code, lobby) for code, lobby in lobbies.items()
        if lobby["public"] and not lobby["started"]
        and 0 < len(lobby["clients"]) < MAX_PLAYERS and 1 in lobby["clients"]
    ]
    visible.sort(key=lambda item: item[1]["created_at"], reverse=True)
    return [
        {
            "code": code,
            "host_name": lobby["host_name"],
            "players": len(lobby["clients"]),
            "max_players": MAX_PLAYERS,
        }
        for code, lobby in visible
    ]

# ── Blind test : proxy vers l'API Deezer ──────────────────────────────────────
# L'API Deezer n'envoie pas d'en-tête CORS, la version web du jeu passe donc par
# ici. Les extraits MP3 (cdnt-preview.dzcdn.net) autorisent le CORS : les joueurs
# les téléchargent directement.

DEEZER_API = "https://api.deezer.com"
# Catégories du blind test : id choisi par l'hôte (cf. CATEGORIES dans BlindTestMiniGameScript.gd)
# → playlists publiques Deezer où piocher. « mix » (Top France + deux blind tests « tubes ») sert de défaut.
# La catégorie « anime » n'est pas ici : elle passe par /blindtest/anime/tracks.
BLINDTEST_CATEGORIES: dict[str, tuple[int, ...]] = {
    "mix": (1109890291, 7089916404, 9431716902),
    "annees_70": (6294946564,),
    "annees_80": (6294938124,),
    "annees_90": (6294920704,),
    "annees_2000": (6294888224,),
    "annees_2010": (6294884764,),
    "rap_fr": (7708037842, 8088416462),
    "variete_fr": (7559081442, 6985188764, 6647148884, 6985222544),
    "rock": (7752152762, 8082104062),
    "rnb": (6299303284,),
    "disney": (613860315, 7548451242, 14511914743),
    "generiques": (55329999,),
}
BLINDTEST_DEFAULT_CATEGORY = "mix"
BLINDTEST_ANIME_PLAYLIST = 15606487923
BLINDTEST_MAX_TRACKS = 20
BLINDTEST_SEARCH_RESULTS = 8

ANIME_TRACKS: dict[str, tuple[str, ...]] = {
    "My Hero Academia": (
        "The Day", "Peace Sign", "Odd future", "Make My Story", "Polaris",
        "Merry-Go-Round", "No.1", "Bokurano",
    ),
    "Fairy Tail": (
        "Breakthrough", "Snow Fairy", "MASAYUME CHASING", "STRIKE BACK",
        "power of the dream", "NO-LIMIT", "DOWN BY LAW", "MORE THAN LiKE",
        "NEVER-END TALE", "Ft.", "Fairy Tail ~Yakusoku No Hi~", "Fiesta",
    ),
    "One Piece": (
        "Brand New World", "Fight Together", "ココロのちず", "Hope", "OVER THE TOP",
        "DREAMIN' ON", "PAINT", "The Peak", "あーーっす！",
    ),
    "Tokyo Ghoul": ("Unravel",),
    "Attack on Titan": (
        "Shinzo wo Sasageyo!", "Jiyuu No Tsubasa", "Red Swan", "The Rumbling",
    ),
    "Sword Art Online": ("Crossing Field",),
    "Naruto": ("GO!!! 15th Anniversary version", "Seishun Kyousoukyoku"),
    "Naruto Shippuden": (
        "Hero's Come Back!!", "Distance", "Blue Bird", "Closer", "Hotarunohikari",
        "Sign", "Toumeidatta Sekai", "Lovers", "Newsong", "Tsukino Ookisa",
        "Silhouette", "Blood Circulator", "Karano Kokoro",
    ),
    "The Seven Deadly Sins": (
        "Seven Deadly Sins", "Howling", "Amegafurukara Nijigaderu",
    ),
    "Fullmetal Alchemist": ("Melissa",),
    "Fullmetal Alchemist: Brotherhood": ("Again",),
    "Demon Slayer": ("Gurenge", "Akeboshi", "Zankyosanka", "Kizuna No Kiseki"),
    "Death Note": ("the WORLD",),
    "The Promised Neverland": ("Touch off",),
    "Code Geass": ("Colors", "O2", "World End"),
    "Food Wars!": ("Symbol", "Chronos", "Last Chapter"),
    "Hunter x Hunter": ("departure!",),
    "Dr. Stone": (
        "Good Morning World!", "Primary Colors", "Paradise", "Wasuregataki", "Haruka",
    ),
    "One-Punch Man": (
        "Uncrowned Greatest Hero", "THE HERO !!: Ikareru Kobushi ni Hi o Tsukero",
    ),
    "Haikyu!!": (
        "Imagination", "Ah Yeah!!", "FLY HIGH!!", "Hikariare", "Toppako", "PHOENIX",
    ),
    "Black Clover": ("Black Catcher", "Black Rover", "JUSTadICE"),
    "Jujutsu Kaisen": ("Kaikai Kitan", "VIVID VICE"),
    "Fire Force": ("Inferno",),
    "Parasyte -the maxim-": ("Let Me Hear",),
    "JoJo's Bizarre Adventure": (
        "Jojo Sono Chino Sadame", "Bloody Stream", "Stand Proud", "chase",
        "Great Days", "Fighting Gold", "HEAVEN'S FALLING DOWN",
        "Steel Ball Run OP: Holy Steel",
    ),
    "Your Lie in April": ("Hikarunara",),
    "Bleach": (
        "*Asterisk", "D-tecnoLife", "Rolling Star", "Alones", "After Dark",
        "Velonica", "Shoujyo S", "Change", "Ranbu No Melody", "Scar", "STARS",
    ),
    "Neon Genesis Evangelion": ("The Cruel Angel's Thesis",),
    "Ranking of Kings": ("Hadaka No Yusha",),
    "Chainsaw Man": ("KICK BACK",),
    "Urusei Yatsura": ("aiue",),
    "SPY x FAMILY": ("Mixed Nuts", "SOUVENIR", "Kura Kura"),
    "Made in Abyss": ("THE SHAPE OF",),
    "Oshi no Ko": ("アイドル",),
    "Overlord": ("HOLLOW HUNGER",),
    "Mashle: Magic and Muscles": ("Bling-Bang-Bang-Born",),
    "Gintama": ("Pray", "Tooi Nioi"),
    "Zom 100: Bucket List of the Dead": ("Song of the Dead",),
}

ANIME_ALIASES: dict[str, tuple[str, ...]] = {
    "My Hero Academia": ("Boku no Hero Academia", "Boku no Hero", "MHA", "BNHA"),
    "Attack on Titan": ("Shingeki no Kyojin", "AOT", "SNK"),
    "Sword Art Online": ("SAO",),
    "Naruto Shippuden": ("Shippuden",),
    "The Seven Deadly Sins": ("Nanatsu no Taizai",),
    "Fullmetal Alchemist": ("Fullmetal Alchemist 2003", "FMA 2003"),
    "Fullmetal Alchemist: Brotherhood": (
        "Fullmetal Alchemist Brotherhood", "FMA Brotherhood", "FMAB",
    ),
    "The Promised Neverland": ("Yakusoku no Neverland",),
    "Code Geass": ("Code Geass: Lelouch of the Rebellion", "Code Geass R2"),
    "Food Wars!": ("Food Wars Shokugeki no Soma", "Shokugeki no Soma", "Food Wars"),
    "Hunter x Hunter": ("Hunter × Hunter", "HxH"),
    "One-Punch Man": ("One Punch Man", "OPM"),
    "Haikyu!!": ("Haikyuu", "Haikyuu!!"),
    "Jujutsu Kaisen": ("JJK",),
    "Fire Force": ("Enen no Shouboutai",),
    "Parasyte -the maxim-": ("Parasyte", "Kiseijuu"),
    "JoJo's Bizarre Adventure": (
        "JoJo", "JoJo's Bizarre Adventure: Phantom Blood",
        "JoJo's Bizarre Adventure: Diamond Is Unbreakable",
        "JoJo's Bizarre Adventure: Golden Wind",
        "JoJo's Bizarre Adventure: Stone Ocean",
        "JoJo's Bizarre Adventure: Steel Ball Run",
    ),
    "Your Lie in April": ("Shigatsu wa Kimi no Uso",),
    "Bleach": ("Bleach Thousand-Year Blood War", "Bleach TYBW"),
    "Neon Genesis Evangelion": ("Evangelion", "NGE"),
    "Ranking of Kings": ("Ousama Ranking",),
    "Urusei Yatsura": ("Lum",),
    "SPY x FAMILY": ("Spy Family",),
    "Made in Abyss": ("Made in Abyss: The Golden City of the Scorching Sun",),
    "Mashle: Magic and Muscles": ("Mashle",),
    "Zom 100: Bucket List of the Dead": ("Zom 100",),
}

def deezer_get(path: str, params: dict) -> dict:
    url = f"{DEEZER_API}{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=6) as resp:
        data = json.loads(resp.read())
    if "error" in data:
        raise RuntimeError(f"{path} : {data['error']}")
    return data


def track_summary(track: dict) -> dict:
    return {
        "id": track.get("id"),
        "title": track.get("title_short") or track.get("title", ""),
        "artist": track.get("artist", {}).get("name", "").replace(";", ", "),
    }


def title_key(title: str) -> str:
    """Clé de dédoublonnage : sans accents, versions « (...) » / « - Remastered » ni ponctuation."""
    short = re.sub(r"[(\[].*?[)\]]", "", title.split(" - ")[0])
    ascii_title = unicodedata.normalize("NFKD", short).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]", "", ascii_title.lower()) or title.lower()


ANIME_TRACK_TO_SHOW = {
    title_key(song_title): anime
    for anime, song_titles in ANIME_TRACKS.items()
    for song_title in song_titles
}


def pick_blindtest_tracks(count: int, category: str) -> list:
    pool = {}
    for playlist_id in BLINDTEST_CATEGORIES[category]:
        try:
            tracks = deezer_get(f"/playlist/{playlist_id}/tracks", {"limit": 500}).get("data", [])
        except Exception as exc:
            print(f"[blindtest] Playlist {playlist_id} ignorée : {exc}")
            continue
        for track in tracks:
            if track.get("readable") and track.get("preview"):
                summary = track_summary(track)
                pool.setdefault(title_key(summary["title"]), {**summary, "preview": track["preview"]})
    if not pool:
        raise RuntimeError("aucun extrait disponible")
    return random.sample(list(pool.values()), min(count, len(pool)))


def anime_for_track(track: dict) -> str | None:
    summary = track_summary(track)
    title = summary["title"]
    anime = ANIME_TRACK_TO_SHOW.get(title_key(title))
    if anime is not None:
        return anime
    for delimiter in (" (", " ["):
        anime = ANIME_TRACK_TO_SHOW.get(title_key(title.split(delimiter, 1)[0].strip()))
        if anime is not None:
            return anime
    return None


def pick_blindtest_anime_tracks(count: int) -> dict:
    tracks = deezer_get(
        f"/playlist/{BLINDTEST_ANIME_PLAYLIST}/tracks", {"limit": 500}
    ).get("data", [])
    pool = {}
    for track in tracks:
        if not track.get("readable") or not track.get("preview"):
            continue
        summary = track_summary(track)
        anime = anime_for_track(track)
        if anime is None:
            continue
        key = (title_key(summary["title"]), summary["artist"].lower())
        pool.setdefault(key, {
            **summary,
            "preview": track["preview"],
            "anime": anime,
            "anime_aliases": [anime, *ANIME_ALIASES.get(anime, ())],
        })
    if not pool:
        raise RuntimeError("aucun extrait anime disponible")

    selected = random.sample(list(pool.values()), min(count, len(pool)))
    show_names = {track["anime"] for track in pool.values()}
    answers = [
        {
            "title": anime,
            "aliases": [anime, *ANIME_ALIASES.get(anime, ())],
        }
        for anime in sorted(show_names)
    ]
    return {"tracks": selected, "answers": answers}


def search_tracks(query: str) -> list:
    results = {}
    for track in deezer_get("/search/track", {"q": query, "limit": 25}).get("data", []):
        summary = track_summary(track)
        results.setdefault((title_key(summary["title"]), summary["artist"].lower()), summary)
    return list(results.values())[:BLINDTEST_SEARCH_RESULTS]


def json_response(status: HTTPStatus, payload: dict) -> Response:
    body = json.dumps(payload).encode()
    headers = Headers()
    headers["Content-Type"] = "application/json; charset=utf-8"
    headers["Content-Length"] = str(len(body))
    headers["Access-Control-Allow-Origin"] = "*"
    headers["Cache-Control"] = "no-store"
    return Response(status.value, status.phrase, headers, body)


async def handle_http(connection: ServerConnection, request: Request):
    """Répond aux routes /lobbies et /blindtest/ ; renvoie None pour laisser passer le handshake WebSocket."""
    url = urllib.parse.urlsplit(request.path)
    if url.path == "/lobbies":
        return json_response(HTTPStatus.OK, {"lobbies": open_lobbies()})
    if not url.path.startswith("/blindtest/"):
        return None
    params = urllib.parse.parse_qs(url.query)
    try:
        if url.path == "/blindtest/tracks":
            category = params.get("category", [BLINDTEST_DEFAULT_CATEGORY])[0]
            if category not in BLINDTEST_CATEGORIES:
                return json_response(HTTPStatus.BAD_REQUEST, {"error": "unknown_category"})
            raw_count = params.get("count", ["10"])[0]
            count = int(raw_count) if raw_count.isdecimal() else 10
            count = min(max(count, 1), BLINDTEST_MAX_TRACKS)
            tracks = await asyncio.to_thread(pick_blindtest_tracks, count, category)
            return json_response(HTTPStatus.OK, {"tracks": tracks})
        if url.path == "/blindtest/anime/tracks":
            raw_count = params.get("count", ["10"])[0]
            count = int(raw_count) if raw_count.isdecimal() else 10
            count = min(max(count, 1), BLINDTEST_MAX_TRACKS)
            payload = await asyncio.to_thread(pick_blindtest_anime_tracks, count)
            return json_response(HTTPStatus.OK, payload)
        if url.path == "/blindtest/search":
            query = params.get("q", [""])[0].strip()[:80]
            results = await asyncio.to_thread(search_tracks, query) if len(query) >= 2 else []
            return json_response(HTTPStatus.OK, {"results": results})
    except Exception as exc:
        print(f"[blindtest] Deezer indisponible : {exc}")
        return json_response(HTTPStatus.BAD_GATEWAY, {"error": "deezer_unavailable"})
    return json_response(HTTPStatus.NOT_FOUND, {"error": "not_found"})


async def fanout(clients: dict, payload, sender_id, exclude=None) -> None:
    """Diffuse en parallele : un client lent ne retarde plus les autres."""
    targets = [
        cws for pid, cws in clients.items()
        if pid != sender_id and pid != exclude
    ]
    if targets:
        await asyncio.gather(
            *(cws.send(payload) for cws in targets), return_exceptions=True
        )


async def send_one(clients: dict, target_id, payload) -> None:
    cws = clients.get(target_id)
    if cws is None:
        return
    try:
        await cws.send(payload)
    except Exception:
        pass


async def handler(ws: ServerConnection) -> None:
    lobby_code: str | None = None
    peer_id: int | None = None

    try:
        # ── Handshake ────────────────────────────────────────────────────────
        raw = await asyncio.wait_for(ws.recv(), timeout=15.0)
        msg = json.loads(raw)
        action = msg.get("action", "")
        code = str(msg.get("code", "")).strip()

        if action == "create":
            if not re.fullmatch(r"\d{4}", code):
                await ws.send(json.dumps({"type": "error", "msg": "invalid_code"}))
                return
            if code in lobbies:
                await ws.send(json.dumps({"type": "error", "msg": "code_taken"}))
                return
            lobby_code = code
            host_name = str(msg.get("host_name", "")).strip()[:HOST_NAME_MAX_LEN].strip() or "Joueur"
            lobbies[code] = {
                "clients": {1: ws},
                "next_id": 2,
                "public": bool(msg.get("public", True)),
                "host_name": host_name,
                "started": False,
                "created_at": asyncio.get_running_loop().time(),
            }
            peer_id = 1
            await ws.send(json.dumps({"type": "id", "id": 1}))
            print(f"[relais] Lobby créé : {code}")

        elif action == "join":
            lobby_code = code
            if code not in lobbies:
                await ws.send(json.dumps({"type": "error", "msg": "lobby_not_found"}))
                return
            lobby = lobbies[code]

            if len(lobby["clients"]) >= MAX_PLAYERS:
                await ws.send(json.dumps({
                    "type": "error",
                    "msg": "lobby_full"
                }))
                await ws.close()
                return
            
            peer_id = lobby["next_id"]
            lobby["next_id"] += 1
            lobby["clients"][peer_id] = ws
            await ws.send(json.dumps({"type": "id", "id": peer_id}))
            # Notifier UNIQUEMENT l'hôte du nouveau pair
            if 1 in lobby["clients"]:
                await lobby["clients"][1].send(
                    json.dumps({"type": "peer_connected", "id": peer_id})
                )
            print(f"[relais] Joueur {peer_id} a rejoint {code}")
        else:
            return

        # ── Routage des paquets ───────────────────────────────────────────────
        async for message in ws:
            lobby = lobbies.get(lobby_code)
            if not lobby:
                break
            clients = lobby["clients"]

            # — Messages JSON (lobby + signaux de jeu) —
            if isinstance(message, str):
                try:
                    msg = json.loads(message)
                    if msg.get("type") == "lobby_settings" and peer_id == 1:
                        if "public" in msg:
                            lobby["public"] = bool(msg["public"])
                        continue
                    if msg.get("type") == "game":
                        target_id = int(msg.get("to", 0))
                        if peer_id == 1 and target_id == 0:
                            # Suivi de l'état de la partie pour la liste /lobbies.
                            game_action = (msg.get("data") or {}).get("action")
                            if game_action == "start_game":
                                lobby["started"] = True
                            elif game_action == "return_to_waiting_room":
                                lobby["started"] = False
                        msg["from"] = peer_id
                        payload = json.dumps(msg)
                        if target_id == 0:
                            await fanout(clients, payload, peer_id)
                        else:
                            await send_one(clients, target_id, payload)
                except Exception:
                    pass
                continue

            # — Paquets binaires (données de jeu futures) —
            if not isinstance(message, bytes) or len(message) < 4:
                continue

            target_id = struct.unpack(">i", message[:4])[0]
            payload = struct.pack(">i", peer_id) + message[4:]

            if target_id == 0:
                # Broadcast : envoyer à tous sauf l'expéditeur
                await fanout(clients, payload, peer_id)
            elif target_id < 0:
                # Broadcast excluant abs(target_id)
                await fanout(clients, payload, peer_id, exclude=abs(target_id))
            else:
                await send_one(clients, target_id, payload)

    except (asyncio.TimeoutError, json.JSONDecodeError):
        pass
    except websockets.exceptions.ConnectionClosed:
        pass
    finally:
        # ── Nettoyage ─────────────────────────────────────────────────────────
        if lobby_code and lobby_code in lobbies and peer_id is not None:
            lobby = lobbies[lobby_code]
            lobby["clients"].pop(peer_id, None)

            disc_msg = json.dumps({"type": "peer_disconnected", "id": peer_id})

            if peer_id == 1:
                # L'hôte s'est déconnecté → fermer le lobby, notifier tous les clients
                for cws in list(lobby["clients"].values()):
                    try:
                        await cws.send(disc_msg)
                    except Exception:
                        pass
                del lobbies[lobby_code]
                print(f"[relais] Lobby {lobby_code} fermé (hôte parti)")
            else:
                # Un client s'est déconnecté → notifier l'hôte
                if 1 in lobby["clients"]:
                    try:
                        await lobby["clients"][1].send(disc_msg)
                    except Exception:
                        pass
                if not lobby["clients"]:
                    del lobbies[lobby_code]


async def main() -> None:
    port = int(os.environ.get("PORT", 8765))
    # compression=None : le deflate coûte plus cher qu'il ne rapporte sur ces petits JSON.
    async with websockets.serve(
        handler, "0.0.0.0", port, compression=None, ping_interval=20, ping_timeout=20,
        process_request=handle_http,
    ):
        print(f"[relais] Serveur démarré sur le port {port}")
        await asyncio.Future()  # tourne indéfiniment


if __name__ == "__main__":
    asyncio.run(main())
