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

`--candidates` задає ліміт окремо для статей Pageviews і місць, для яких запитуються фото. Типове значення — 30, діапазон — від 1 до 40. Звіт показує кількість HTTP-спроб за джерелами, діагностику P18 і ліцензій та перші 20 кандидатів для маршруту. Щоб перевірити конкретне місце за межами цього списку, додайте `--inspect-qid` з його Wikidata ID. Зі свіжим кешем звіт не запитує P18 повторно. Для перевірки збереженої подорожі з новим збагаченням використайте `--refresh`.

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

- Один повний пошук — до 9 послідовних запитів Geoapify та 440 сирих об’єктів. Верхня оцінка за коректними відповідями — 22 кредити, по одному за кожні 20 результатів з округленням угору. Фактичне списання показує кабінет Geoapify. Після таймауту, 429 або іншої помилки поточного запиту скрипт зупиняє пошук і залишає попередні записи. Автоматичного повтору платіжного запиту немає. [Places API](https://apidocs.geoapify.com/docs/places/) · [Тарифи Geoapify](https://www.geoapify.com/pricing/)
- Однаковий типізований OSM ID у Geoapify та Overpass відповідає одному запису з `source=osm`. Без OSM ID використовується `source=geoapify` і ключ `geo:` + SHA-256 від повного `place_id`. Зміна ідентифікатора самим провайдером може дати новий запис, якщо його не вдасться зіставити за Wikidata та відстанню. Поточна схема також не зберігає окремий час свіжості для кожного провайдера або підтверджену мову кешованої назви.
- Біля майбутніх результатів треба показувати посилання «Powered by Geoapify» й атрибуцію OpenStreetMap contributors для OSM-даних. Фото Commons потребують власної атрибуції автора й ліцензії. [Вимоги Geoapify](https://www.geoapify.com/pricing/) · [OpenStreetMap](https://www.openstreetmap.org/copyright)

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

- `places.updated_at` позначає підтверджене отримання місця від активного джерела. Міський кеш вважається свіжим, якщо має запис за останні 7 днів. Для порожніх вибірок і спроб імпорту окремої мітки в схемі немає. Застарілі місця не видаляються автоматично.
- Окремого строку 30 днів для описів і фото поточна схема не відстежує. Збагачення виконується під час успішного оновлення місць, до 80 Wikidata ID. Часткові помилки відображаються у звіті. `--refresh` дозволяє повторити спробу. Для незалежного розкладу доречні погоджені мітки оновлення Wikidata та Commons і стани джерел на рівні міста.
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

[Алгоритм персоналізованого маршруту](itinerary.md) описує профілі темпу, вікові обмеження, вечірні підказки, запуск CLI й збереження відвідувань. Номер 006 зарезервовано для майбутнього збереження рекомендацій і бюджету.
