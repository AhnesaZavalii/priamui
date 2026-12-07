# База даних Priamui

- `schema.sql` створює таблиці, ключі, обмеження, індекси й identity-колонки у схемі `public`.
- `seed.sql` додає 11 початкових категорій туристичних місць і виставляє наступний ID категорії на 12.

## Створення бази з нуля

Потрібні сервер і клієнтські утиліти PostgreSQL. Виконуйте команди з кореня проєкту. У прикладі `localhost:5432` — адреса вашого сервера, а `priamui_user` — наявна роль із правом створювати бази. За потреби замініть ці значення. Обидва файли застосовуються один раз до нової порожньої бази, у вказаному порядку.

```sh
createdb -h localhost -p 5432 -U priamui_user -E UTF8 priamui
psql -X -h localhost -p 5432 -U priamui_user -d priamui -v ON_ERROR_STOP=1 -f database/schema.sql
psql -X -h localhost -p 5432 -U priamui_user -d priamui -v ON_ERROR_STOP=1 -f database/seed.sql
```

Для підключення застосунку вкажіть відповідні `DB_HOST`, `DB_PORT`, `DB_NAME`, `DB_USER` і `DB_PASSWORD`. Репозиторій використовує імена таблиць без префікса схеми, тому в `search_path` ролі має бути доступна `public` (це стандартне налаштування PostgreSQL).

Після завантаження `SELECT count(*) FROM public.categories;` має повернути 11. Для оновлення наявної бази потрібна окрема міграція.
