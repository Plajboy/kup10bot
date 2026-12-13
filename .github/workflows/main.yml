name: Kup10 Bot V5

on:
  schedule:
    # UTC 04:00 - 20:00 = Türkiye saatiyle (UTC+3) 07:00 - 23:00 arası her saat başı
    - cron: "0 4-20 * * *"
  workflow_dispatch:

permissions:
  contents: write

concurrency:
  group: kup10-publisher
  cancel-in-progress: false

jobs:
  run-bot:
    runs-on: ubuntu-latest
    timeout-minutes: 25

    steps:
      - name: Depoyu al
        uses: actions/checkout@v4
        with:
          fetch-depth: 0

      - name: Python kur
        uses: actions/setup-python@v5
        with:
          python-version: "3.11"
          cache: pip
          cache-dependency-path: requirements.txt

      - name: Bağımlılıkları kur
        run: |
          python -m pip install --upgrade pip
          pip install -r requirements.txt

      - name: Botu çalıştır
        env:
          GEMINI_API_KEY: ${{ secrets.GEMINI_API_KEY }}
          IG_ACCESS_TOKEN: ${{ secrets.IG_ACCESS_TOKEN }}
          IG_USER_ID: ${{ secrets.IG_USER_ID }}
          GITHUB_TOKEN: ${{ secrets.GITHUB_TOKEN }}
          GITHUB_REPOSITORY: ${{ github.repository }}
          GITHUB_REF_NAME: ${{ github.ref_name }}
          KUP10_RAW_CURRENT_URL: https://raw.githubusercontent.com/${{ github.repository }}/${{ github.ref_name }}/current.json
          IG_GRAPH_API_VERSION: v27.0
        run: python -u bot.py

      - name: Geçmişi kaydet
        if: always()
        run: |
          rm -f story.jpg reel.mp4
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          if [ -f history.json ]; then
            git add history.json
          fi
          if [ -f current.json ]; then
            git add current.json
          fi
          if ! git diff --cached --quiet; then
            git commit -m "Update Kup10 state and history"
            git pull --rebase --autostash origin "${GITHUB_REF_NAME}"
            git push origin "${GITHUB_REF_NAME}"
          fi
