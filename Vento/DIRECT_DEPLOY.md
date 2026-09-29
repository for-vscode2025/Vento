# Railwayga deploy

Repo `Vento/` papkasidan deploy qilinadi (root emas).

## Sozlash

1. New Project → Deploy from GitHub → ushbu repo.
2. Build context sifatida `Vento/` papkasini tanlash (root emas).
3. Volume ulash: Mount path `/app/data` (SQLite va session shu yerda saqlanadi).
4. Variables bo'limiga `.env.example` dagi qiymatlarni kiritish:
   `API_ID`, `API_HASH`, `BOT_TOKEN`, `SUPER_ADMIN_ID`, ixtiyoriy `SECOND_ADMIN_ID`,
   `ADMIN_REPORT_CHAT_ID`, `VENTO_ECO_MODE`.
5. `VENTO_DATA_DIR=/app/data`.

## Mahalliy tekshirish

```bash
cd Vento
cp .env.example .env
docker compose up -d --build
docker compose logs -f
```

## Baza

`bot_database.db` repoga kirmaydi (gitignore). Railwaydagi konteynerga faylni
`/app/data/database/bot_database.db` yo'liga joylashtirish kerak, so'ng botni
qayta ishga tushirish kifoya.
