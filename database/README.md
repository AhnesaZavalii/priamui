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

### Міжнародні назви наявних міст

Відкрийте [міграцію 004](migrations/004_city_international_names.sql) у pgAdmin та виконайте весь файл для наявної БД. Вона додає nullable-поля `international_name` і `geonames_id` до `cities`. Унікальний GeoNames ID потрібен, щоб майбутній імпорт не дублював місто, якщо в джерелі змінилися назва або координати.

Задайте `PRIAMUI_IMPORT_DSN` у PowerShell. Скрипт використовує лише локальні `.geonames/cities1000.zip` і `.geonames/alternateNamesV2.zip`. Спочатку перевірте зіставлення в транзакції лише для читання. Потім за потреби запустіть запис окремо:

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.backfill_city_international_names --dry-run --data-dir .\.geonames
& .\.venv\Scripts\python.exe -B -m scripts.backfill_city_international_names --apply --data-dir .\.geonames
```

Скрипт вимагає збігу країни, точних координат і наявної назви з одним чинним записом GeoNames. Неоднозначні та незнайдені міста залишаються в довіднику зі старими даними. Ідентифікатори, локальні назви, координати й зв’язки з подорожами зберігаються. Пріоритет має чинна англійська альтернативна назва. За її відсутності береться основна назва GeoNames або наявна ASCII-назва для основної назви з нелатинськими літерами. Виконайте це заповнення перед наступним імпортом нових міст. [Формат архівів GeoNames](https://download.geonames.org/export/dump/readme.txt)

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

## Туристичні місця з Geoapify та Wikimedia

Типове джерело — Geoapify Places. Скрипт бере `GEOAPIFY_API_KEY` із середовища процесу. `.env` він не читає. Для локальної перевірки запустіть із кореня проєкту в PowerShell:

```powershell
$geoKey = Read-Host 'Ключ Geoapify' -AsSecureString
$env:GEOAPIFY_API_KEY = [System.Net.NetworkCredential]::new('', $geoKey).Password
$env:PRIAMUI_API_CONTACT = Read-Host 'Контакт для Wikimedia (email або HTTPS-сторінка)'
try {
    & .\.venv\Scripts\python.exe -B -m scripts.import_places --probe
    if ($LASTEXITCODE -eq 0) {
        & .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --candidates 30
    }
} finally {
    Remove-Item Env:GEOAPIFY_API_KEY,Env:PRIAMUI_API_CONTACT
    Remove-Variable geoKey
}
```

Без `--trip-id` перевірка використовує центр Парижа (широта 48.85341, довгота 2.3488, країна FR), без підключення до PostgreSQL. Типовий радіус — 6000 м. Параметр `--radius` приймає значення від 100 до 20000 м. Країна обмежує вибірку разом із колом. Для подорожі координати та код країни беруться з її міста.

`--candidates` задає ліміт окремо для статей Pageviews і місць, для яких запитуються фото. Типове значення — 30, діапазон — від 1 до 40. Звіт показує кількість HTTP-спроб за джерелами, діагностику P18 і ліцензій та перші 20 кандидатів для маршруту. Щоб перевірити конкретне місце за межами цього списку, додайте `--inspect-qid` з його Wikidata ID. Зі свіжим кешем можна продовжити збагачення через `--enrich-only`. Прапорець `--refresh` примусово оновлює пошук місць, зберігаючи окремі строки актуальності метаданих.

Для окремої тестової БД із наявною подорожжю додайте до блоку `try` команди нижче. Замініть 5 на ID подорожі в тестовій БД. `--refresh` примусово обходить свіжий спільний кеш міста.

```powershell
$env:PRIAMUI_PLACES_DSN = Read-Host 'DSN тестової PostgreSQL, без пароля'
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --trip-id 5 --refresh
# Для явно погодженого запису запускайте окремо:
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --trip-id 5 --refresh
Remove-Item Env:PRIAMUI_PLACES_DSN
```

### Категорії Geoapify

| № | Категорія | Ключі Geoapify |
|---|---|---|
| 1 | Визначні місця | `tourism.sights`, `tourism.attraction`, `heritage` |
| 2 | Історія та архітектура | `tourism.sights.archaeological_site`, `castle`, `building`, `fort`, `memorial`, `place_of_worship`, `ruines` із префіксом `tourism.sights.`; також `heritage` |
| 3 | Мистецтво та культура | `entertainment.museum`, `entertainment.culture`, `tourism.attraction.artwork` |
| 4 | Природа та парки | `leisure.park`, `natural.protected_area`, `natural.mountain.peak` |
| 5 | Ресторани та кафе | `catering.restaurant`, `catering.cafe`, `catering.fast_food`, `catering.ice_cream` |
| 6 | Розваги | `entertainment.zoo`, `aquarium`, `theme_park`, `water_park`, `cinema`, `bowling_alley` із префіксом `entertainment.` |
| 7 | Шопінг | `commercial.shopping_mall`, `commercial.marketplace`, `commercial.gift_and_souvenir` |
| 8 | Пляжі та відпочинок | `beach`, `leisure.picnic.picnic_site`, `leisure.spa` |
| 9 | Оглядові майданчики | `tourism.attraction.viewpoint` |
| 10 | Активний відпочинок | `entertainment.activity_park`, `entertainment.flying_fox`, `entertainment.miniature_golf` |
| 11 | Нічне життя | `adult.nightclub`, `catering.bar`, `catering.pub`, `catering.biergarten` |

### Ліміти, ідентифікація й атрибуція

- Один повний пошук — до 14 послідовних запитів Geoapify та 600 сирих об’єктів. Верхня оцінка за коректними відповідями — 30 кредитів, по одному за кожні 20 результатів з округленням угору. Фактичне списання показує кабінет Geoapify. Після таймауту, 429 або іншої помилки поточного запиту скрипт зупиняє пошук і залишає попередні записи. Автоматичного повтору платіжного запиту немає. [Places API](https://apidocs.geoapify.com/docs/places/) · [Тарифи Geoapify](https://www.geoapify.com/pricing/)
- Однаковий типізований OSM ID у Geoapify та Overpass відповідає одному запису з `source=osm`. Без OSM ID використовується `source=geoapify` і ключ `geo:` + SHA-256 від повного `place_id`. Зміна ідентифікатора самим провайдером може дати новий запис, якщо його не вдасться зіставити за Wikidata та відстанню. Мітки часу пошуку, Wikidata, Pageviews і Commons зберігаються окремо.
- Біля результатів треба показувати посилання «Powered by Geoapify» й атрибуцію OpenStreetMap contributors для OSM-даних. Фото Commons потребують власної атрибуції автора й ліцензії. [Вимоги Geoapify](https://www.geoapify.com/pricing/) · [OpenStreetMap](https://www.openstreetmap.org/copyright)

### Міграція 007 і пошук поблизу

Для БД після 006 виконайте повністю [007_place_significance.sql](migrations/007_place_significance.sql) один раз у Query Tool pgAdmin. Свіжа схема вже містить зміни. Міграція не перепризначає місця і не переписує подорожі чи результати. До першої оцінки додаткові поля старих записів порожні.

- У `places` зберігаються `tourist_type`, оцінка 0–100 у `significance_score`, рівень 1–3 або NULL у `significance_tier`, дата `assessed_at` і дати перевірок `wikidata_checked_at`, `pageviews_checked_at`, `photo_checked_at`. Компактний JSONB `tourism_metadata` містить вибрані типові теги й категорії джерел, ознаки спадщини, локалізації, кількість мовних версій та назви файлів P18 для наступних пакетів. Великі сирі відповіді не зберігаються. [Формули й обмеження оцінки](itinerary.md) є спільними для вебзастосунку та CLI.
- `nearby_places(destination_id, place_id, distance_m, verified_at)` пов’язує місто призначення з фактичним об’єктом. Первинний ключ складений, обидва ID є зовнішніми ключами. У `places.city_id` залишається реальне місто. Для нового імпорту Geoapify за подорожжю перевіряються код країни, нормалізована назва міста з адреси і єдиний відповідний запис GeoNames у межах 20 км від точки. Зіставлення враховує локальну та міжнародну назви. Конфлікти, невідповідності та неоднозначні збіги пропускаються. Це консервативний фільтр, межі муніципалітету він не доводить. Dry-run без БД не перевіряє довідник міст.
- `place_search_cache` фіксує останню успішну непорожню вибірку міста, версію пошуку та обидва радіуси. Строк 7 діб. Оновлення оцінки або статистики саме по собі не продовжує цей строк. Відсутність нового запису після міграції спричиняє оновлення на наступній явній генерації. Перегляд готової подорожі ніколи не запускає пошук.
- Основне коло 6 км тепер має 11 груп до 520 об’єктів, включно з додатковими окремими запитами для музеїв і для соборів, веж та міських воріт. Для більшої чи меншої центральної зони є `--radius`. Географічний довідник не містить площі, полігонів або населення для надійної автоматичної зміни масштабу. Не слід вважати коло адміністративною межею.
- Додаткове коло регулюється через `--nearby-radius` від 100 до 50000 м, значення 0 вимикає новий широкий пошук. Три запити з лімітами 20, 20, 40 охоплюють `entertainment.theme_park` і `water_park`, `entertainment.zoo` і `aquarium`, а також `tourism.sights.castle`, `manor`, `fort` і `archaeological_site` з відповідними префіксами. Палаци можуть бути позначені замками або садибами. Гарантії отримання конкретного об’єкта немає. Старі записи не видаляються при зменшенні радіуса. Пошук і планування є окремими операціями.
- Вибір до 80 QID за спробу віддає пріоритет ще не обробленим записам і профільним об’єктам. Wikidata отримує до 50 ID за виклик. Sitelinks перевіряються для різних мов, окремо визначається стаття англійською. Для ранжування збагачення використовується оцінка місця плюс 8 за збіг інтересу і до 8 за первинні ознаки джерела. Без відповідного інтересу для ресторанів, магазинів і нічного життя віднімається 15. Фото до балів не входить. Відсутність рівня відсуває запис далі в черзі.
- Статистика збирається лише для en.wikipedia за три попередні повні місяці UTC. Повторені статті групуються, пропуски мають пріоритет перед старим виміром. Лише повні відповіді змінюють `popularity_views` і `popularity_updated_at`. Успішну перевірку без повного періоду запам’ятовуємо до зміни місяця. Мережева помилка не позначає об’єкт перевіреним. Атрибуція потрібна навіть для мініатюр.
- Верхня межа за один запуск туристичного імпорту становить 48 HTTP-спроб сумарно, з повторами і резервом Commons. Без розширення до 26 кредитів Geoapify, з ним до 30. Пакет `--enrich-only` не звертається до Geoapify. Повторна спроба продовжує обробку за збереженими мітками. Dry-run витрачає квоту за реальні запити, але не зберігає прогрес. Зміни й позначка покриття фіксуються в одній транзакції після мережевих викликів.

Приклад із налаштованими змінними середовища. Кожен рядок виконується окремо після перегляду результатів попереднього.

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --trip-id 5 --refresh --nearby-radius 50000 --candidates 30
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --trip-id 5 --refresh --nearby-radius 50000 --candidates 30
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --trip-id 5 --enrich-only --candidates 30
```

### SQL-перевірка якості вибірки

Для подорожі 5 нижче враховуються як власні місця міста, так і перевірені зв’язки поблизу. Для іншої подорожі змініть ID. Перший запит показує покриття за рівнями. У групі NULL можуть бути старі необроблені об’єкти та вже оцінені, але відсіяні місця. Для розрізнення перевірте `assessed_at`.

```sql
WITH candidates AS (
    SELECT p.*, n.destination_id IS NOT NULL AS nearby
    FROM trips t
    JOIN places p ON p.city_id = t.city_id
        OR EXISTS (SELECT 1 FROM nearby_places x
                   WHERE x.destination_id = t.city_id AND x.place_id = p.id)
    LEFT JOIN nearby_places n ON n.destination_id = t.city_id AND n.place_id = p.id
    WHERE t.id = 5
)
SELECT significance_tier, count(*) AS places,
       count(*) FILTER (WHERE nearby) AS nearby,
       count(*) FILTER (WHERE tourist_type = 'amusement') AS theme_parks,
       count(wikidata_id) AS wikidata, count(description) AS descriptions,
       count(*) FILTER (WHERE image_url IS NOT NULL AND image_attribution IS NOT NULL
                          AND image_license IS NOT NULL) AS photos,
       count(popularity_views) AS with_views,
       count(*) FILTER (WHERE popularity_views IS NOT NULL
           AND date_trunc('month', popularity_updated_at AT TIME ZONE 'UTC')
               = date_trunc('month', now() AT TIME ZONE 'UTC')) AS current_views
FROM candidates
GROUP BY significance_tier
ORDER BY significance_tier NULLS LAST;
```

Другий запит показує фактичне місто, важливі й виїзні об’єкти, а також кілька QID з наданого аудиту для ручної перевірки. Ці приклади не використовуються алгоритмом.

```sql
SELECT p.name, c.name AS actual_city, n.distance_m, p.wikidata_id,
       p.tourist_type, p.significance_tier, p.significance_score,
       p.tourism_metadata->>'languages' AS languages,
       p.popularity_views, p.popularity_updated_at
FROM trips t
JOIN places p ON p.city_id = t.city_id OR EXISTS (
    SELECT 1 FROM nearby_places x
    WHERE x.destination_id = t.city_id AND x.place_id = p.id
)
JOIN cities c ON c.id = p.city_id
LEFT JOIN nearby_places n ON n.destination_id = t.city_id AND n.place_id = p.id
WHERE t.id = 5 AND (n.place_id IS NOT NULL OR p.significance_tier = 1
    OR p.wikidata_id IN ('Q309458','Q550','Q28785','Q2919066','Q726781'))
ORDER BY p.significance_tier NULLS LAST, p.significance_score DESC NULLS LAST, p.name;
```

Після явного оновлення маршруту перевірте розклад. Колонки таблиці places відображають поточну оцінку, а примітки — значення на момент побудови нового плану.

```sql
SELECT v.day_number, v.visit_order, v.visit_time, v.duration_minutes,
       p.name, p.tourist_type, p.significance_tier, v.notes
FROM trip_places v JOIN places p ON p.id = v.place_id
WHERE v.trip_id = 5
ORDER BY v.day_number, v.visit_order;
```

### Чи потрібне ще одне джерело

| Джерело | Сильні сторони | Обмеження та зберігання |
|---|---|---|
| [Geoapify Places](https://apidocs.geoapify.com/docs/places/) | Геометрія, конкретні типи, OSM ID і QID. Відомий бюджет кредитів. | Групові ліміти й нерівномірні теги. Немає надійного спільного показника відгуків у поточній вибірці. Потрібна атрибуція Geoapify та OSM. |
| [Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing), [Wikimedia Analytics](https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/documentation/access-policy.html) | Відкрита структурована ідентифікація, мови, опис, порівнювані перегляди. QID, координати і дати придатні для PostgreSQL. | Інтерес читачів статті може залежати від подій у медіа. Відсутність статті не означає відсутність туристів. Для Commons діють умови конкретного зображення. |
| [Google Places API (New)](https://developers.google.com/maps/documentation/places/web-service/data-fields) | Рейтинг, кількість оцінок, туристичні типи й Google Place ID можуть допомогти в пошуку популярних кандидатів. | Поля rating і userRatingCount належать до Enterprise. Для Google ID знадобиться окрема відповідність за назвою, координатами, адресою і перевіркою неоднозначних збігів. Умови обмежують довготривале збереження контенту. |

За [прайсом Google](https://developers.google.com/maps/billing-and-pricing/pricing) у першому оплачуваному діапазоні Nearby Search Enterprise коштує 35 USD за 1000 викликів, Place Details Enterprise — 20 USD за 1000 після безоплатного обсягу відповідного SKU. Перед інтеграцією потрібно перевірити актуальні тарифи й регіональні умови. [Політика Places](https://developers.google.com/maps/documentation/places/web-service/policies) дозволяє зберігати Place ID, але не дає загального дозволу постійно накопичувати рейтинги й відгуки. Потрібні атрибуція Google Maps і перевірка правил показу на карті. Новий API не підключено.

Wikidata Query Service вже підключено як незалежне додаткове джерело, див. розділ нижче. Google Places не підключено.

## Додаткове джерело Wikidata Query Service

### Чому потрібне нове джерело

Geoapify повертає обмежені за кількістю вибірки: у реальній перевірці 13 із 14 груп досягли ліміту, і другорядні об’єкти витісняли головні. Дані неоднорідні: відсутні QID, мовні версії та Pageviews, тому значущі місця отримували занизькі рівні, а басейни й установи помилково вважалися парками чи палацами. Додатково існувало замкнене коло: низька оцінка → кінець черги збагачення → метадані не з’являються → оцінка не зростає. WDQS не замінює Geoapify. Він додає значущих кандидатів за **класами Wikidata**, а не за назвами місць.

### Архітектура

```
TripSources.discover / scripts.import_places
        │
 place_service.collect_places ── Geoapify (за потреби, кеш place_search_cache, 7 діб)
        │                      └─ wikidata_discovery_service.discover (кеш .wikidata-cache, 7 діб)
        │                             └─ 10 коротких SPARQL-запитів (по одному на групу)
        ├─ assign_wikidata_locations  (країна + адміністративні назви + GeoNames)
        ├─ merge_discovery            (QID → назва/тип/відстань; без об’єднання різних QID)
        ├─ enrich_wikidata / update_views / enrich_images  (черга enrichment_potential)
        └─ PlaceRepository.save       (places, place_categories, nearby_places)
```

Файли: `services/wikidata_discovery_service.py` (запити, розбір, кеш), `services/place_service.py` (прив’язка до міста, злиття, черга), `services/place_quality.py` (класифікація, `enrichment_potential`), `services/trip_sources.py` (вебгенерація), `scripts/import_places.py` (CLI), `repositories/place_repository.py` (джерело `wikidata`). Схема БД після міграції 007 не змінювалася.

### Використані класи Wikidata

Усі значення зібрані в словнику `CLASSES`. Кожен клас перевіряється як QID у `build_query`. **Жоден із цих класів, а також властивості P31, P279, P625, P131, P17, P297, P1435 не перевірявся реальним запитом до WDQS**, бо реальні зовнішні запити поки не дозволені. Перед першим живим запуском виконайте `--dry-run` і перегляньте діагностику груп.

| Ключ | QID | Група |
|---|---|---|
| tourist_attraction | Q570116 | landmarks, nearby_sights |
| landmark | Q2319498 | landmarks, nearby_sights |
| tower | Q12518 | landmarks |
| monument | Q4989906 | landmarks |
| architectural_structure | Q811979 | heritage (лише з P1435) |
| museum | Q33506 | museums, nearby_sights |
| palace, castle | Q16560, Q23413 | palaces, nearby_sights |
| cathedral, basilica | Q2977, Q163687 | cathedrals |
| park, garden | Q22698, Q1107656 | parks |
| amusement_park | Q194195 | entertainment, nearby_entertainment |
| zoo, aquarium | Q43501, Q2281788 | entertainment, nearby_entertainment |
| neighborhood, street | Q123705, Q79007 | urban |

Не покриті окремими класами оглядові майданчики, аквапарки та історичні райони за точнішими типами: їхні QID не вдалося підтвердити без живого запиту. Частину таких об’єктів знайде Geoapify або група landmarks.

### Структура SPARQL-запиту

Кожна група має власний запит, щоб один великий клас не займав весь ліміт. Усередині групи гілки `UNION` мають власний поріг sitelinks.

```sparql
SELECT ... WHERE {
  { SELECT DISTINCT ?item ?coord ?sitelinks ?hint WHERE {
      SERVICE wikibase:around { ?item wdt:P625 ?coord .
        bd:serviceParam wikibase:center "Point(довгота широта)"^^geo:wktLiteral .
        bd:serviceParam wikibase:radius "6.0" . }          # км
      { VALUES ?class { wd:Q... } ?item wdt:P31/wdt:P279* ?class .
        ?item wikibase:sitelinks ?sitelinks . FILTER(?sitelinks >= N)
        BIND("landmark" AS ?hint) }
      UNION { ... наступна гілка ... }
    } ORDER BY DESC(?sitelinks) LIMIT 40 }
  OPTIONAL { мітки uk/en, стаття en.wikipedia, сайт P856, країна P297, спадщина P1435 }
  OPTIONAL { P131 до трьох рівнів із мітками uk/en }
}
```

`around` обмежує пошук колом, підзапит бере лише найвідоміші сутності за кількістю sitelinks, а зовнішня частина додає мітки лише для цих сутностей. Усі географічні сутності радіуса не завантажуються. Групи міста мають радіус `--radius` (6 км), виїзні групи `nearby_entertainment` і `nearby_sights` — до 50 км з порогами 1 (розваги), 10 (палаци), 25 (музеї), 40 (пам’ятки).

### Відповідь, помилки й повторні спроби

- Відповідь має містити `results.bindings`. Інакше це помилка, а не порожній результат. Некоректні рядки потрапляють до діагностики відхилених.
- Запит без повторів: один HTTP-запит на групу з тайм-аутом (5, 50) с і паузою 1 с між запитами. **HTTP 429** (також 5xx чи тайм-аут) зупиняє решту мережевих запитів запуску, `Retry-After` показується в повідомленні. Агресивних повторів немає.
- Успішна група пишеться до `.wikidata-cache/` (файл JSON на координати, каталог ігнорується Git). Строк 7 діб, `QUERY_VERSION` скидає кеш при зміні запитів. Після збою використовується застарілий запис групи, але результат не вважається повним. Без жодних даних помилка WDQS лише потрапляє до попереджень, а Geoapify і збережені місця працюють як раніше.
- User-Agent містить контакт із `PRIAMUI_API_CONTACT` або адресу проєкту. Вимкнути джерело можна змінною `PRIAMUI_WIKIDATA_DISCOVERY=0`.

### Географічна належність

Результат WDQS не приписується місту автоматично. `assign_wikidata_locations` вимагає: код країни P297 збігається з країною міста, відстань не перевищує радіус групи, а назви P131 (районний, міський і вищий рівні, uk та en) відповідають **єдиному** запису GeoNames у межах 20 км (`name` або `international_name`). Від найточнішого рівня шукаємо перший рівень із збігом. Якщо їх кілька або жодного, об’єкт відхиляється з причиною: «країна не збігається», «поза радіусом пошуку», «немає адміністративної належності», «населений пункт не знайдено», «неоднозначний населений пункт», «інший населений пункт поза режимом виїздів». Місця в сусідніх містах отримують `city_id` справжнього міста й запис `nearby_places` із відстанню до 50 км.

### Об’єднання з Geoapify та кешем

- Ідентифікатор WDQS-запису `wd:Q…` (джерело `places.source = 'wikidata'`). Якщо QID уже є в наявному записі (Geoapify чи кеш), використовується старий ідентифікатор, отже зв’язки з подорожами зберігаються. QID збігається в межах 2 км (координати OSM і Wikidata для великих об’єктів різняться). Різні QID не об’єднуються ніколи.
- Запис без QID об’єднується лише за трьох умов: однакова нормалізована назва (або альтернативна), відстань до 400 м і сумісна родина типів (музей з музеєм, палац з пам’яткою, парк розваг з парком розваг). Тоді він отримує QID.
- Метадані об’єднуються: спадщина зберігається, якщо хоча б одне джерело її підтвердило, важливість береться максимальна, мови й sitelinks доповнюються. Повторний імпорт не створює дублікатів завдяки `ON CONFLICT (source, external_id)` та пошуку за QID.
- Посилання на англомовну Wikipedia надходить уже у відповіді WDQS, тому Pageviews можна отримати без чекання на `wbgetentities`. Фото, опис і мови, як і раніше, збагачуються пакетами з Wikidata і Commons разом з атрибуцією та ліцензією.

### Ліміт HTTP-запитів

Окремий запуск `--wikidata-only`: до 10 запитів WDQS, до 2 пакетів Wikidata, до 3 хвиль Commons і до 30 запитів Pageviews, з повторами не більше 72 HTTP-спроб. Автоматична генерація з оновленням Geoapify: 14 Geoapify + 10 WDQS + збагачення, також не більше 72. Без Geoapify і WDQS наявні ліміти (48) не змінилися. За свіжих кешів туристичних HTTP-запитів немає.

### Команди PowerShell

Усі команди виконуються з кореня проєкту, потрібні `PRIAMUI_PLACES_DSN` (робоча БД, лише читання для dry-run) та `PRIAMUI_API_CONTACT`. Geoapify не запускається і кредити не витрачаються. Реальні запити до WDQS відбуваються при виконанні цих команд, тож запускайте їх свідомо.

```powershell
# Перегляд без запису до БД. Кеш .wikidata-cache все одно записується.
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --trip-id 5 --wikidata-only --candidates 30
# Явний запис результату до БД після перегляду діагностики.
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --trip-id 5 --wikidata-only --candidates 30
# Ігнорувати кеш WDQS і виконати запити повторно.
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --trip-id 5 --wikidata-only --refresh
# Далі, за потреби, наступний пакет метаданих без WDQS і Geoapify.
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --trip-id 5 --enrich-only --candidates 30
```

Діагностика показує кандидати за групами, використаний кеш, нові місця й збіги з наявними, відхилених із причинами та вибіркою назв, населений пункт кожного позаміського місця, кількість місць за Tier, повноту метаданих, найкращих 20 кандидатів, **усі парки розваг незалежно від позиції**, HTTP-запити за сервісами (з рядком WDQS) і витрати кредитів Geoapify (0 у цьому режимі).

### SQL для перевірки результату

```sql
-- Місця з WDQS і їхній рівень (для подорожі 5).
SELECT p.name, p.wikidata_id, p.source, c.name AS actual_city, n.distance_m,
       p.tourist_type, p.significance_tier, p.significance_score,
       p.tourism_metadata->>'sitelinks' AS sitelinks, p.tourism_metadata->>'wd_group' AS wd_group
FROM trips t
JOIN places p ON p.city_id = t.city_id OR EXISTS (
    SELECT 1 FROM nearby_places x WHERE x.destination_id = t.city_id AND x.place_id = p.id)
JOIN cities c ON c.id = p.city_id
LEFT JOIN nearby_places n ON n.destination_id = t.city_id AND n.place_id = p.id
WHERE t.id = 5 AND (p.source = 'wikidata' OR p.tourism_metadata ? 'sitelinks')
ORDER BY p.significance_tier NULLS LAST, p.significance_score DESC NULLS LAST;

-- Усі парки розваг і зоопарки у вибірці незалежно від рівня.
SELECT p.name, p.wikidata_id, p.tourist_type, p.significance_tier, n.distance_m
FROM trips t JOIN places p ON p.city_id = t.city_id
     OR EXISTS (SELECT 1 FROM nearby_places x WHERE x.destination_id = t.city_id AND x.place_id = p.id)
LEFT JOIN nearby_places n ON n.destination_id = t.city_id AND n.place_id = p.id
WHERE t.id = 5 AND p.tourist_type IN ('amusement', 'small_amusement', 'water_park', 'zoo');

-- Дублікати за QID (результат має бути порожнім).
SELECT wikidata_id, count(*) FROM places WHERE wikidata_id IS NOT NULL
GROUP BY wikidata_id, city_id HAVING count(*) > 1;
```

### Відомі обмеження

- Класи й властивості Wikidata ще не перевірені живим запитом, тому покриття, швидкість і навантаження публічного сервісу потрібно виміряти під час першого dry-run. Застосунок не гарантує, що конкретна пам’ятка буде знайдена.
- sitelinks включають не лише Wikipedia. Після `wbgetentities` використовується точна кількість мовних версій.
- Адміністративна прив’язка залежить від повноти P131 і назв у довіднику GeoNames. Невпевнені випадки відхиляються, тому частина значущих місць може не потрапити до вибірки.
- Кеш WDQS локальний (файли) і не поширюється між комп’ютерами. Працює лише за наявності каталогу з правом запису.

## Додаткове джерело Overpass

Overpass запускається лише з `--source overpass`. Перевірка працює без PostgreSQL і Wikimedia та шукає максимум один вузол у радіусі 25 м від центру Парижа. Нуль вузлів у коректній відповіді теж підтверджує доступність сервера.

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.import_places --probe --source overpass
```

Основний сервер — `https://overpass-api.de/api/interpreter`, резервний — `https://overpass.private.coffee/api/interpreter`. Їх можна задати через `--overpass-primary` і `--overpass-fallback` або через `PRIAMUI_OVERPASS_PRIMARY` і `PRIAMUI_OVERPASS_FALLBACK`. Щоб ізолювати перевірку одного сервера, вкажіть його в обох параметрах.

```powershell
$overpass = 'https://overpass.private.coffee/api/interpreter'
& .\.venv\Scripts\python.exe -B -m scripts.import_places --probe --source overpass --overpass-primary $overpass --overpass-fallback $overpass
```

Діагностика показує сервер, статус і час кожної спроби. Імпортер надсилає Overpass QL через POST як поле `data`, запитує JSON і використовує ідентифікатор проєкту в User-Agent. Таймаути з’єднання й читання — 5 і 30 с, для читання probe — 12 с. На 502, 503, 504 або мережеву помилку дозволена одна повторна спроба на сервері. Якщо потрібно чекати понад 8 с за `Retry-After`, поточний запуск завершується без наступної спроби. Після переходу на резервний наступні групи запитуються там. Відповіді 429, відмова в доступі та неповні вибірки не запускають перехід на резервний сервер.

Запускайте з кореня проєкту в Windows PowerShell. Для User-Agent укажіть контактну адресу або HTTPS-сторінку, через яку з вами можуть зв’язатися. Скрипт читає параметри запуску із середовища поточного PowerShell.

```powershell
$env:PRIAMUI_API_CONTACT = Read-Host 'Контакт для Wikimedia (email або HTTPS-сторінка)'
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --source overpass
```

Ця команда бере приблизний центр Парижа та працює без з’єднання з PostgreSQL. Щоб взяти координати з подорожі №5, укажіть DSN БД, до якої маєте окремий дозвіл на доступ. Для сервера з автентифікацією використовуйте PostgreSQL password file.

```powershell
$env:PRIAMUI_PLACES_DSN = Read-Host 'DSN дозволеної PostgreSQL, без пароля'
& .\.venv\Scripts\python.exe -B -m scripts.import_places --dry-run --source overpass --trip-id 5 --refresh
```

`--dry-run --trip-id` читає місто й кеш у транзакціях лише для читання. Для окремо погодженого запису використайте команду нижче. Перший запис рекомендується перевірити на тестовій БД із завантаженою схемою, категоріями та власною тестовою подорожжю.

```powershell
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --source overpass --trip-id 5
# Явно повторити пошук і збагачення після часткового збою:
& .\.venv\Scripts\python.exe -B -m scripts.import_places --apply --source overpass --trip-id 5 --refresh
Remove-Item Env:PRIAMUI_PLACES_DSN,Env:PRIAMUI_API_CONTACT
```

Діагностика показує кількість OSM-елементів, пропуски, дублікати, розподіл за ID категорій, відомості про фото й перегляди, приклади місць і помилки джерел. Код виходу `0` означає завершення без виявлених помилок джерел, `2` означає частковий результат або використання кешу після збою, `1` — помилку без результату. У режимі запису придатні часткові результати можуть бути збережені навіть за коду `2`.

### Категорії й обсяг пошуку

Пошук охоплює радіус 4 км навколо координат міста. Три запити охоплюють 11 категорій із квотою до 45 OSM-об’єктів на категорію. Окремий запит із тією самою квотою шукає об’єкти з Wikidata або Wikipedia в категоріях 1, 2, 3 і 9, щоб енциклопедичні пам’ятки мали незалежну вибірку. Overpass не сортує за переглядами, тому і ця квота може відсікти популярні місця. `out count` показує, де спрацював ліміт, і дає змогу виявити обірвану відповідь. У разі помилки будь-якої групи свіжий результат не зберігається, а звіт використовує наявний кеш. Один об’єкт може мати кілька категорій. Для `way` і `relation` зберігається `center`, який повернув Overpass.

| № | Категорія | Теги OpenStreetMap |
|---|---|---|
| 1 | Визначні місця | `tourism=attraction`, `amenity=place_of_worship` |
| 2 | Історія та архітектура | `historic=castle,monument,memorial,ruins,archaeological_site,fort,city_gate,building` |
| 3 | Мистецтво та культура | `tourism=museum,gallery,artwork`, `amenity=theatre,arts_centre` |
| 4 | Природа та парки | `leisure=park,garden,nature_reserve`, `natural=waterfall,peak` |
| 5 | Ресторани та кафе | `amenity=restaurant,cafe,fast_food,ice_cream` |
| 6 | Розваги | `tourism=theme_park,zoo,aquarium`, `leisure=water_park,amusement_arcade`, `amenity=cinema` |
| 7 | Шопінг | `shop=mall,department_store,boutique,gift,clothes`, `amenity=marketplace` |
| 8 | Пляжі та відпочинок | `natural=beach`, `leisure=beach_resort,picnic_table`, `tourism=picnic_site` |
| 9 | Оглядові майданчики | `tourism=viewpoint`, `tower:type=observation` |
| 10 | Активний відпочинок | `leisure=sports_centre,climbing,fitness_station`, `sport=climbing,canoe,skiing`, `route=hiking,bicycle` |
| 11 | Нічне життя | `amenity=nightclub,bar,pub,biergarten` |

### Кеш і ліцензії

- `places.updated_at` позначає підтверджене отримання місця від активного джерела. Для додаткового Overpass діє перевірка наявності свіжого запису за 7 днів. Географічне покриття Geoapify відстежується окремо. Для порожніх вибірок і спроб імпорту окремої мітки в схемі немає. Застарілі місця не видаляються автоматично.
- Після 007 час останньої перевірки Wikidata і невдалого пошуку ліцензованої фотографії відстежується окремо. Після успішної відповіді нова спроба допускається через 30 діб. Для збереженої атрибутованої фотографії повторного пошуку немає.
- Pageviews підсумовує три попередні повні календарні місяці за UTC для `en.wikipedia/all-access/user/monthly`. Загальний ліміт — 48 HTTP-спроб за запуск, включно з повторними. Pageviews залишає частину бюджету для Commons. Порядок кандидатів враховує туристичну значущість, категорії, інтереси вибраної подорожі й підтверджені дані. Перегляди додають обмежену вагу. Якщо відсутній місяць, показник лишається невідомим або зберігається попередній вимір з його датою.
- Commons повертає мініатюру шириною до 640 px. Для пріоритетних місць скрипт перевіряє до трьох варіантів P18, якщо попередній не пройшов перевірку. Фото зберігається лише за наявності автора, сторінки джерела та підтвердженої ліцензії CC BY, CC BY-SA або CC0. [Метадані MediaWiki](https://www.mediawiki.org/wiki/API:Imageinfo) · [Правила повторного використання Commons](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia)
- Надійна ідентичність OSM — пара джерела й типізованого ID, наприклад `osm` і `way:123`. Альтернативні типізовані ID одного місця можна стабільно закріпити окремою таблицею відповідностей. Поточне зіставлення додатково вимагає того самого Wikidata ID та відстані до 150 м у межах міста.
- Дані OSM отримуються через Overpass і поширюються за ODbL. Для публічного показу місць потрібна атрибуція OpenStreetMap contributors. [OpenStreetMap](https://www.openstreetmap.org/copyright)
- Структуровані дані Wikidata використовуються за CC0. Текст статей Wikipedia не завантажується. [Ліцензування Wikidata](https://www.wikidata.org/wiki/Wikidata:Licensing)
- У Commons ліцензія визначається для кожного файлу. Імпортер приймає фото лише з відомим автором, URL сторінки джерела й підтвердженими CC BY, CC BY-SA або CC0. Атрибуція включає автора, сторінку файла та URL ліцензії. Її потрібно відображати разом із фото. [Повторне використання матеріалів Commons](https://commons.wikimedia.org/wiki/Commons:Reusing_content_outside_Wikimedia)
- Статистика Wikimedia Analytics API доступна за CC0 1.0. [Політика використання Analytics API](https://doc.wikimedia.org/generated-data-platform/aqs/analytics-api/documentation/access-policy.html)

Для SQL-тестів місць задайте `PRIAMUI_PLACES_TEST_DSN` на окрему порожню тимчасову БД `priamui_test_*`. Для тестів планувальника використовуйте іншу БД через `PRIAMUI_TEST_DSN`. Обидві БД тести ініціалізують самостійно.

## Житло через SerpApi Google Hotels

Імпортер бере `SERPAPI_API_KEY` із середовища процесу. Для перевірки без PostgreSQL запустіть одну з команд із кореня проєкту. `--probe` виконує один пошук і показує до однієї пропозиції. `--dry-run` типово шукає житло для двох дорослих у Парижі на 20–25 грудня 2026 року в EUR. Кожен із цих запусків може використати квоту SerpApi.

```powershell
$serpKey = Read-Host 'Ключ SerpApi' -AsSecureString
$env:SERPAPI_API_KEY = [System.Net.NetworkCredential]::new('', $serpKey).Password
try {
    & .\.venv\Scripts\python.exe -B -m scripts.import_accommodation --dry-run
} finally {
    Remove-Item Env:SERPAPI_API_KEY
    Remove-Variable serpKey
}
```

Дати та гостей у демонстраційному пошуку можна змінити параметрами `--check-in`, `--check-out`, `--adults` і `--children-ages 5,12`. `--rooms 2` та `--budget 3000` впливають на локальне ранжування. `--has-pets` вмикає фільтр тварин. Локалізація запиту — `hl=en`, `gl=ua`. Для дитини віком 0 років до API передається 1. [Параметри Google Hotels API](https://serpapi.com/google-hotels-api) · [Коди зручностей](https://serpapi.com/google-hotels-amenities)

Для перевірки збереженої подорожі задайте `PRIAMUI_ACCOMMODATION_DSN` окремо. Для цих прикладів використовуйте тестову PostgreSQL та замініть 5 на ID подорожі в ній. Лише `--apply` записує пропозиції. `--dry-run --trip-id` читає параметри й кеш у транзакціях лише для читання.

```powershell
$env:PRIAMUI_ACCOMMODATION_DSN = Read-Host 'DSN тестової PostgreSQL (без пароля)'
try {
    & .\.venv\Scripts\python.exe -B -m scripts.import_accommodation --dry-run --trip-id 5
    # Для перевірки запису в тестовій БД запустіть окремо:
    & .\.venv\Scripts\python.exe -B -m scripts.import_accommodation --apply --trip-id 5
} finally {
    Remove-Item Env:PRIAMUI_ACCOMMODATION_DSN
}
```

- Типові ліміти — 10 пропозицій, одна сторінка та нуль запитів деталей. `--limit` можна збільшити до 40, `--pages` до 3, `--details` до 5. Наступна сторінка потрібна лише коли відібраних пропозицій замало. Деталі додаються для найкращих кандидатів із неповними даними. [Формат пропозицій](https://serpapi.com/google-hotels-properties) · [Формат деталей](https://serpapi.com/google-hotels-property-details)
- Кеш діє 15 хвилин і прив’язаний до параметрів пошуку. PostgreSQL повторно використовується для звичайного пошуку, якщо в останній вибірці вистачає пропозицій. Порожня вибірка кешується в межах процесу. `--refresh` обходить локальний кеш. Під час мережевого пошуку `no_cache=true` запитує нові ціни у SerpApi. При помилці попередні дані можуть бути показані з позначкою про непідтверджені ціну й доступність.
- Для наявної БД перед імпортом виконайте в pgAdmin [міграцію житла](migrations/001_accommodation_prices_and_links.sql). Нова БД отримує потрібні поля з `schema.sql`. Суми, збережені до міграції, отримують невідомий статус податків.
- Кожна доступна ціна зберігається разом зі статусом `after_tax`, `before_tax` або `unspecified`. Відсутні сума та статус залишаються `NULL`. Ціни з непідтвердженими податками можна враховувати як орієнтир. `website_url`, `property_url` і `booking_url` зберігаються окремо. Посилання бронювання може пропонувати інший тариф. Наявність потрібної кількості кімнат і ціна для всієї групи потребують підтвердження у постачальника.
- `external_id` містить версований відбиток параметрів і стабільний ключ об’єкта. Повторний імпорт тієї самої пропозиції оновлює рядок транзакційно та зберігає `is_selected`. Раніше збережені пропозиції, яких немає в новій вибірці, не видаляються й не вважаються результатами нового пошуку.

Для SQL-тестів житла задайте `PRIAMUI_ACCOMMODATION_TEST_DSN` на третю порожню тимчасову БД `priamui_test_*`.

## Авіаквитки через SerpApi Google Flights

Імпортер використовує `SERPAPI_API_KEY` із середовища процесу. Без `--trip-id` шукає перельоти Варшава → Париж на 20 грудня та Париж → Варшава на 25 грудня 2026 року для двох дорослих у EUR. Обидва запити шукають квитки в один бік економкласу. Дати демонстрації можна змінити через `--start-date` і `--end-date`. [Google Flights API](https://serpapi.com/google-flights-api)

```powershell
$flightKey = Read-Host 'Ключ SerpApi' -AsSecureString
$env:SERPAPI_API_KEY = [System.Net.NetworkCredential]::new('', $flightKey).Password
try {
    & .\.venv\Scripts\python.exe -B -m scripts.import_flights --dry-run
} finally {
    Remove-Item Env:SERPAPI_API_KEY
    Remove-Variable flightKey
}
```

Для збереженої подорожі задайте також `PRIAMUI_TRANSPORT_DSN` і вкажіть її ID. Перед запуском із `--trip-id` на наявній БД виконайте [міграцію 002](migrations/002_flight_offer_metadata.sql). Вона додає основу ціни й окреме посилання пошуку в `transport_offers`, а також логотип і клас у `transport_segments`. На новій БД поля створює `schema.sql`.

```powershell
# За заданих SERPAPI_API_KEY і PRIAMUI_TRANSPORT_DSN:
& .\.venv\Scripts\python.exe -B -m scripts.import_flights --dry-run --trip-id 5
# Окремий запуск для запису після перевірки:
& .\.venv\Scripts\python.exe -B -m scripts.import_flights --apply --trip-id 5 --refresh
```

- Пошук запускається за `need_flight=true`. Авіаквитки для дітей 2–11 років запитуються в категорії `children`, від 12 років — у `adults`. Для немовлят до 2 років закладено одне місце на колінах на фактичного дорослого, решті запитуються окремі місця. Вік мандрівників у БД лишається без змін. Умови перевезення дітей і тварин підтверджуйте в авіакомпанії. [Категорії пасажирів Google Flights](https://www.google.com/travel/flights/)
- Google Flights Autocomplete повертає кандидатів. Щоб перевірити країну, відстань та часовий пояс, імпортер зіставляє їхні коди IATA з локальним зрізом [airportsdata](https://github.com/mborsetti/airportsdata/tree/2ebe87f9f98f76f6edb084ea51283b85f1b5fe0f) за ліцензією MIT. Ліцензія є в `services/data/airports.LICENSE`. Рейси з непідтверджуваним місцевим часом пропускаються. Для поїздки одним днем перевіряється повернення того самого дня та щонайменше дві години між рейсами в одному аеропорту. [Flights Autocomplete](https://serpapi.com/google-flights-autocomplete-api)
- До двох запитів рейсів і двох Autocomplete на запуск. Перевірені аеропорти кешуються на сім днів у локальному `.flight-cache/`, ціни — на 15 хвилин у межах процесу й у PostgreSQL для останнього записаного набору параметрів. `--refresh` оминає кеш цін. Під час збою використовується попередня вибірка з позначкою про непідтверджену доступність.
- Доступні ціни зберігаються з основою `unknown`, бо відповідь списку не уточнює, чи ціна за пасажира, чи за групу. Вартість у двох незалежних напрямках не складається в тариф туди й назад. Посилання відкриває публічний пошук за аеропортами та датою. Запити деталей бронювання не виконуються. [Ціни в Google Flights API](https://serpapi.com/google-flights-api) · [Booking Options](https://serpapi.com/google-flights-booking-options)
- Імпорт оновлює той самий рейс за стабільним ідентифікатором сегментів і зберігає `is_selected`. Дані записуються однією транзакцією. Якщо ціна застаріла або пропозиція зникла з актуального набору, запис не слід показувати як доступний.

Для SQL-тестів транспорту задайте `PRIAMUI_TRANSPORT_TEST_DSN` на окрему порожню тимчасову БД `priamui_test_*`.

## Потяги й автобуси через Omio (API.SH)

Імпортер бере `APISH_API_KEY` із середовища. Демонстраційний пошук без PostgreSQL використовує Варшаву та Париж, 20–25 грудня 2026 року, двох дорослих і EUR. Дати можна змінити через `--start-date` та `--end-date`. Для збереженої подорожі вибираються лише види транспорту, позначені в її налаштуваннях. Фактичний вік дітей передається без змін. Для дорослих, вік яких не зберігається в БД, використовується 30 років. Його можна змінити параметром `--adult-age`.

Omio Places отримує `cities.international_name`, а діагностика показує локальну назву. За відсутності міжнародної назви скрипт завершує пошук до HTTP-запитів. Перед перевіркою наявної подорожі застосуйте міграцію 004 і заповніть назви з GeoNames. Міжнародна назва також підходить як текстовий параметр `q` у Google Hotels і Google Flights Autocomplete. Поточні перевірені запити Google лишаються без змін. [GeoNames](https://download.geonames.org/export/dump/readme.txt) · [Google Hotels](https://serpapi.com/google-hotels-api) · [Google Flights Autocomplete](https://serpapi.com/google-flights-autocomplete-api)

```powershell
$omioKey = Read-Host 'Ключ API.SH' -AsSecureString
$env:APISH_API_KEY = [System.Net.NetworkCredential]::new('', $omioKey).Password
try {
    & .\.venv\Scripts\python.exe -B -m scripts.import_ground_transport --dry-run
} finally {
    Remove-Item Env:APISH_API_KEY
    Remove-Variable omioKey
}
```

Для збереженої подорожі задайте також `PRIAMUI_TRANSPORT_DSN` і вкажіть її ID. Перед імпортом у наявну БД виконайте [міграцію 003](migrations/003_ground_transport_metadata.sql). Вона додає одне nullable-поле `provider_details` у `transport_offers` для нормалізованих ідентифікаторів Omio, доступності, тарифів, умов пересадки й перевірених міст. Нова БД отримує поле з `schema.sql`.

```powershell
# За заданих APISH_API_KEY та PRIAMUI_TRANSPORT_DSN:
& .\.venv\Scripts\python.exe -B -m scripts.import_ground_transport --dry-run --trip-id 5
# Запис запускається окремо після перевірки:
& .\.venv\Scripts\python.exe -B -m scripts.import_ground_transport --apply --trip-id 5 --refresh
```

- За запуск виконується до двох пошуків міст і двох пошуків рейсів. Підтверджені Omio ID кешуються на сім днів у `.omio-cache/`. Типовий ліміт відповіді — 60 варіантів на напрямок (`--limit` до 300). З них відбирається до п’яти для кожного виду транспорту й напрямку. Звіт показує списані кредити за полем або заголовком API. Якщо провайдер не повідомив витрати, звіт це позначає. [Omio Places](https://api.sh/docs/omio-places) · [Omio Search](https://api.sh/docs/omio-search)
- Ціни кешуються на п’ять хвилин у процесі та в PostgreSQL для останньої записаної вибірки за тими самими параметрами. `--refresh` оминає кеш цін. Для отримання актуальних цін мережевий пошук використовує `fresh=1`. У разі помилки автоматичних повторів немає. Попередні пропозиції позначаються як непідтверджені та показуються без посилань старої пошукової сесії. Успішна порожня відповідь у режимі `--apply` позначає попередню вибірку неактуальною зі збереженням її записів. [Правила кешу API.SH](https://api.sh/docs) · [Помилки API.SH](https://api.sh/docs/errors)
- Ціна має основу `unknown`, доки провайдер не підтвердить її семантику. Якщо повідомлено залишок місць, пропозиції з недостатньою кількістю відсіюються. Для поїздки одним днем перевіряється повернення того самого дня з запасом 30 хвилин на тій самій станції або 90 хвилин між станціями. Умови перевезення тварин, доступність і тариф варто підтверджувати у перевізника. Посилання пошуку й бронювання зберігаються окремо.
- Оновлення записує автобуси, потяги й послідовні сегменти однією транзакцією. Воно зберігає `is_selected` і працює лише з пропозиціями джерела `apish_omio`.

Для SQL-тестів Omio задайте `PRIAMUI_OMIO_TEST_DSN` на окрему порожню тимчасову БД `priamui_test_*`.

## Відомі обмеження для наступного етапу

- Основа ціни транспортних пропозицій не підтверджена. Наразі ціни придатні для порівняння пропозицій, а остаточну суму за всю групу потрібно перевіряти у перевізника.
- Статус податків і зборів залежить від даних постачальника житла. Остаточну ціну за всю групу й доступність потрібної кількості кімнат потрібно підтвердити під час бронювання.
- Умови перевезення домашніх тварин потрібно перевіряти в обраного перевізника.
- Посилання на автобусні результати Omio може відкривати вкладку `train`. У цьому разі перейдіть на вкладку автобусів на сайті Omio.
- Маршрут і проживання потрібно узгоджувати з фактичним місцевим часом прибуття та відправлення, зокрема для нічних рейсів.

### Перевірка транспортних пропозицій

У pgAdmin можна переглянути пропозиції збереженої подорожі, підставивши її ID:

```sql
SELECT id, transport_type, direction,
       operator, departure_station,
       arrival_station, departure_time,
       arrival_time, duration_minutes,
       stops, price, currency
FROM transport_offers
WHERE trip_id = 5
ORDER BY transport_type, direction, price;
```

## Формування маршруту зі збережених даних

Для наявної БД відкрийте [міграцію 005](migrations/005_travel_pace.sql) у Query Tool pgAdmin і виконайте весь файл. Він додає `trip_preferences.travel_pace` зі значеннями `relaxed`, `balanced`, `active`. Наявні записи отримують `balanced`. Нова БД створюється одразу з цими обмеженнями через `schema.sql`. Узгодженість знімків свіжої та оновленої схем можна перевірити через `verify_schema.sql`.

[Алгоритм персоналізованого маршруту](itinerary.md) описує профілі темпу, вікові обмеження, вечірні підказки, запуск CLI й збереження відвідувань.

## Автоматична генерація у Flask

Після 001–005 один раз виконайте [міграцію 006](migrations/006_trip_plan_results.sql) у Query Tool pgAdmin до запуску нової версії застосунку. Таблиця `trip_plan_results` зберігає стан завдання і підсумок останньої успішної публікації. Міграція не запускає пошук і не змінює попередні маршрути. Після 006 застосуйте також [007](migrations/007_place_significance.sql). Нова база зі свіжого `schema.sql` уже має обидва оновлення.

[Автоматична генерація подорожі](generation.md) описує порядок викликів, кешування, транзакції, захист від повторного запуску, обмеження та ручну перевірку.
