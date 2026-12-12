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

## Географічний довідник GeoNames

Джерело — [GeoNames Gazetteer](https://download.geonames.org/export/dump/), ліцензія [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). Імпорт перевіряє та відбирає записи, а за запитом підставляє українські назви. `cities1000` охоплює весь світ, але включає лише населені пункти за критеріями GeoNames щодо населення або адміністративного статусу. [Опис формату GeoNames](https://download.geonames.org/export/dump/readme.txt)

Виконайте з кореня проєкту в Windows PowerShell. Перший запуск завантажить файли до ігнорованої папки `.geonames`. Наступні запуски використають файли з цієї папки. Dry-run перевіряє записи без підключення до PostgreSQL.

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\import_geonames.py --dry-run --ukrainian
```

Якщо автоматичне завантаження недоступне, покладіть [countryInfo.txt](https://download.geonames.org/export/dump/countryInfo.txt), [cities1000.zip](https://download.geonames.org/export/dump/cities1000.zip) і, для українських назв, [alternateNamesV2.zip](https://download.geonames.org/export/dump/alternateNamesV2.zip) у `.geonames`. Розпаковувати ZIP-файли не потрібно.

```powershell
& .\.venv\Scripts\python.exe -B .\scripts\import_geonames.py --offline --dry-run --ukrainian
```

Для запису явно вкажіть DSN **окремої тестової БД**, у якій уже виконано `schema.sql` і `seed.sql`. Нижче наведено приклад для тимчасового локального сервера. Імпортер не читає `.env`. Для сервера з паролем використайте PostgreSQL password file.

```powershell
$env:PRIAMUI_IMPORT_DSN = 'host=127.0.0.1 port=55439 dbname=priamui_test_geo user=priamui_test'
try {
    & .\.venv\Scripts\python.exe -B .\scripts\import_geonames.py --offline --apply --ukrainian
} finally {
    Remove-Item Env:PRIAMUI_IMPORT_DSN
}
```

Якщо `--ukrainian` вимкнено або відповідної української назви немає, зберігається назва з основного файлу GeoNames. Для вже наявних країн зіставлення відбувається за кодом, назва лишається без змін. Конфлікт унікальної назви між різними кодами відкочує весь імпорт. Міста звіряються за країною, назвою та координатами з урахуванням кількості однакових рядків. Повторний імпорт того самого знімка з тими самими параметрами не додає записів. Наявні рядки та їхні ID зберігаються.

Щоб оновлювати назви чи координати між знімками або додавати локалізацію до вже імпортованих міст без ризику дублювання, потрібна окремо погоджена міграція. Вона може додати унікальний `geonames_id` для міст і окрему таблицю назв з мовним кодом для пошуку різними мовами. До того часу використовуйте той самий знімок і режим локалізації для повторних запусків. Для нечутливого до регістру пошуку кирилицею БД має використовувати локаль, що підтримує відповідні Unicode-перетворення.

## Серверний інтерфейс планувальника

Маршрути доступні лише після входу й підтвердження пошти. Планувальник відкривається на головній сторінці. `GET /trips/new` повертає CSRF-токен і довідники. `GET /trips/locations/countries?q=…` та `GET /trips/locations/cities?country_id=…&q=…` повертають до 20 збігів за запитом до 100 символів. Країни без міст та історичний код `CS` приховані в пошуку.

`POST /trips/new` приймає поля форми `application/x-www-form-urlencoded` або `multipart/form-data`, зокрема `csrf_token`. Дати передаються у форматі `YYYY-MM-DD`. Прапорці надсилаються як `y` або пропускаються. Списки передаються як повторювані поля з однаковим іменем.

| Поля | Призначення |
|---|---|
| `country_id`, `city_id`, `start_date`, `end_date` | Напрямок і дати. Початок не раніше сьогодні за датою сервера. |
| `adults`, `children`, `child_ages`, `has_pets` | Мінімум один дорослий. Для кожної дитини потрібен вік від 0 до 17 років. |
| `budget`, `currency` | Бюджет усієї групи із десятковою крапкою та код валюти. |
| `need_accommodation`, `rooms_count` | Якщо позначено житло, потрібна щонайменше одна кімната й принаймні дві дати включно. |
| `need_transport`, `transport_types`, `departure_country_id`, `departure_city_id` | Якщо позначено транспорт, потрібні країна, місто та хоча б один із `flight`, `bus`, `train`. |
| `category_ids` | Необов’язковий список ID категорій. |

Обмеження першої версії — **20 мандрівників разом** і **30 календарних днів включно**. Після успіху POST повертає `201`, ID, тривалість, адресу підсумку у `summary_url` і заголовок `Location`. Маршрути `GET /trips/<id>` і `GET /trips/<id>/summary` повертають дані або сторінку підсумку власнику. Для чужого або відсутнього запису обидва маршрути повертають `404`.

Інтеграційні тести запускаються з `PRIAMUI_TEST_DSN`, який має вказувати на **порожню тимчасову** PostgreSQL з назвою БД, що починається з `priamui_test_`. Вони самі завантажують схему та категорії. Без цього параметра інтеграційні тести пропускаються. Команда запуску — `& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v`.
