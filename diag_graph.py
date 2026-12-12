import os
import requests

API_VERSION = os.getenv("IG_GRAPH_API_VERSION", "v27.0")
GRAPH = f"https://graph.facebook.com/{API_VERSION}"


def main():
    token = os.getenv("IG_ACCESS_TOKEN", "").strip()
    ig_id = os.getenv("IG_USER_ID", "").strip()

    print(f"API_VERSION={API_VERSION} | IG_USER_ID={ig_id or 'YOK'} | TOKEN={'VAR' if token else 'YOK'}")
    if not token or not ig_id:
        return

    # 1. Token ve temel izin kontrolü
    r_me = requests.get(
        f"{GRAPH}/me",
        params={"fields": "id,name", "access_token": token},
        timeout=20,
    )
    print("1) /me:", r_me.status_code, r_me.text)

    r_perms = requests.get(
        f"{GRAPH}/me/permissions",
        params={"access_token": token},
        timeout=20,
    )
    print("2) /me/permissions:", r_perms.status_code, r_perms.text)

    # 2. Hedef Instagram hesabının okunabilirliği
    r_ig = requests.get(
        f"{GRAPH}/{ig_id}",
        params={"fields": "id,username,account_type", "access_token": token},
        timeout=20,
    )
    print("3) /ig_id:", r_ig.status_code, r_ig.text)

    # 3. İçerik konteyneri uç noktasına yetki/blok kontrolü (geçersiz URL ile test)
    r_test = requests.post(
        f"{GRAPH}/{ig_id}/media",
        data={
            "image_url": "https://example.com/nonexistent-test-image.jpg",
            "media_type": "STORIES",
            "access_token": token,
        },
        timeout=25,
    )
    print("4) /ig_id/media test:", r_test.status_code, r_test.text)


if __name__ == "__main__":
    main()
