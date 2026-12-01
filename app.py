import json
import os
import time
import uuid
import jwt
import requests
from flask import Flask, jsonify, request
from flask_cors import CORS
from google.auth.transport.requests import Request
from google.oauth2 import service_account

app = Flask(__name__)
CORS(app)

ISSUER_ID = os.environ.get("ISSUER_ID", "").strip()
FRONTEND_URL = os.environ.get("FRONTEND_URL", "https://arma2472.github.io").strip().rstrip("/")
GOOGLE_CREDS_JSON = os.environ.get("GOOGLE_CREDS_JSON", "").strip()

WALLET_SCOPE = "https://www.googleapis.com/auth/wallet_object.issuer"
WALLET_BASE_URL = "https://walletobjects.googleapis.com/walletobjects/v1"


def charger_credentials_google():
    if not GOOGLE_CREDS_JSON:
        raise RuntimeError("Variable GOOGLE_CREDS_JSON manquante sur Render.")
    try:
        data = json.loads(GOOGLE_CREDS_JSON)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GOOGLE_CREDS_JSON invalide : {exc}") from exc
    return service_account.Credentials.from_service_account_info(data, scopes=[WALLET_SCOPE])


def obtenir_wallet_access_token(creds):
    if not creds.valid:
        creds.refresh(Request())
    return creds.token


def recuperer_joueur_roblox(pseudo):
    resp_user = requests.post(
        "https://users.roblox.com/v1/usernames/users",
        json={"usernames": [pseudo], "excludeBannedUsers": True},
        timeout=10,
    )
    resp_user.raise_for_status()
    users = resp_user.json().get("data") or []
    if not users:
        return None

    user = users[0]
    user_id = user["id"]

    resp_thumb = requests.get(
        "https://thumbnails.roblox.com/v1/users/avatar-headshot",
        params={
            "userIds": user_id,
            "size": "150x150",
            "format": "Png",
            "isCircular": "false",
        },
        timeout=10,
    )
    resp_thumb.raise_for_status()
    thumbs = resp_thumb.json().get("data") or []
    headshot_url = thumbs[0].get("imageUrl") if thumbs and thumbs[0].get("state") == "Completed" else None

    return {
        "id": user_id,
        "name": user["name"],
        "display_name": user.get("displayName") or user["name"],
        "headshot_url": headshot_url,
        "profile_url": f"https://www.roblox.com/users/{user_id}/profile",
    }


def synchroniser_objet_wallet(access_token, object_id, generic_object):
    headers = {"Authorization": f"Bearer {access_token}"}
    url = f"{WALLET_BASE_URL}/genericObject/{object_id}"
    check = requests.get(url, headers=headers, timeout=10)
    if check.status_code == 200:
        patch_resp = requests.patch(url, headers=headers, json=generic_object, timeout=10)
        patch_resp.raise_for_status()
        return True
    if check.status_code == 404:
        return False
    check.raise_for_status()
    return False


def creer_lien_save_wallet(creds, generic_class, generic_object):
    now = int(time.time())
    payload = {
        "iss": creds.service_account_email,
        "aud": "google",
        "typ": "savetowallet",
        "iat": now,
        "origins": [FRONTEND_URL],
        "payload": {
            "genericClasses": [generic_class],
            "genericObjects": [generic_object],
        },
    }
    token = jwt.encode(payload, creds._signer._key, algorithm="RS256")
    if isinstance(token, bytes):
        token = token.decode("utf-8")
    return f"https://pay.google.com/gp/v/save/{token}"


@app.get("/api/health")
def health():
    return jsonify({"ok": True})


@app.get("/api/roblox-carte")
def generer_carte_roblox():
    if not ISSUER_ID:
        return jsonify({"ok": False, "error": "Variable ISSUER_ID manquante."}), 500

    pseudo = (request.args.get("username") or "").strip().lstrip("@")
    if not pseudo:
        return jsonify({"ok": False, "error": "Paramètre username requis."}), 400

    try:
        joueur = recuperer_joueur_roblox(pseudo)
        if not joueur:
            return jsonify({"ok": False, "error": "Joueur Roblox introuvable."}), 404

        creds = charger_credentials_google()
        access_token = obtenir_wallet_access_token(creds)

        class_id = f"{ISSUER_ID}.roblox_headshot_v1"
        object_id = f"{ISSUER_ID}.roblox_{joueur['id']}"

        generic_class = {
            "id": class_id,
            "classTemplateInfo": {
                "cardTemplateOverride": {
                    "cardRowTemplateInfos": [
                        {
                            "twoItems": {
                                "startItem": {
                                    "firstValue": {
                                        "fields": [{"fieldPath": "object.textModulesData['handle']"}]
                                    }
                                },
                                "endItem": {
                                    "firstValue": {
                                        "fields": [{"fieldPath": "object.textModulesData['user_id']"}]
                                    }
                                },
                            }
                        }
                    ]
                }
            },
        }

        generic_object = {
            "id": object_id,
            "classId": class_id,
            "state": "ACTIVE",
            "hexBackgroundColor": "#111827",
            "cardTitle": {"defaultValue": {"language": "fr", "value": "Profil Roblox"}},
            "header": {"defaultValue": {"language": "fr", "value": joueur["display_name"]}},
            "subheader": {"defaultValue": {"language": "fr", "value": f"@{joueur['name']}"}},
            "textModulesData": [
                {"id": "handle", "header": "Pseudo", "body": f"@{joueur['name']}"},
                {"id": "user_id", "header": "ID Roblox", "body": str(joueur["id"])},
            ],
            "linksModuleData": {
                "uris": [
                    {
                        "uri": joueur["profile_url"],
                        "description": "Voir le profil Roblox",
                        "id": "roblox_profile",
                    }
                ]
            },
            "barcode": {
                "type": "QR_CODE",
                "value": joueur["profile_url"],
                "alternateText": f"@{joueur['name']}",
            },
        }

        if joueur["headshot_url"] and joueur["headshot_url"].startswith("https://"):
            generic_object["heroImage"] = {
                "sourceUri": {"uri": joueur["headshot_url"]},
                "contentDescription": {
                    "defaultValue": {"language": "fr", "value": f"Tête de {joueur['display_name']}"}
                },
            }

        deja_mis_a_jour = synchroniser_objet_wallet(access_token, object_id, generic_object)
        save_url = creer_lien_save_wallet(creds, generic_class, generic_object)

        return jsonify(
            {
                "ok": True,
                "request_id": str(uuid.uuid4()),
                "updated_existing": deja_mis_a_jour,
                "player": joueur,
                "save_to_wallet_url": save_url,
            }
        )
    except requests.RequestException as exc:
        return jsonify({"ok": False, "error": f"Erreur réseau / API : {exc}"}), 502
    except RuntimeError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
