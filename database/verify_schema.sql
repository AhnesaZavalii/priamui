-- Виконайте в обох базах з однаковим search_path, наприклад "$user", public.
-- Експортуйте результат у CSV та порівняйте файли. Порядок рядків фіксований.
-- Порівнюйте чисте розгортання з базою після міграцій 001–007.
-- Знімок враховує travel_pace, обчислювані напрямки trip_plan_results і складені ключі пропозицій.
-- Міграція 007 також додає ознаки places, зв’язки nearby_places та place_search_cache.
WITH tables AS (
    SELECT c.oid, c.relname AS table_name
    FROM pg_catalog.pg_class AS c
    JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public'
      AND c.relkind IN ('r', 'p')
),
referential_actions (code, action) AS (
    VALUES ('a', 'NO ACTION'), ('r', 'RESTRICT'), ('c', 'CASCADE'),
           ('n', 'SET NULL'), ('d', 'SET DEFAULT')
),
snapshot AS (
    SELECT 'table' AS section, t.table_name, t.table_name AS object_name,
           NULL::integer AS position, '{}'::jsonb AS details
    FROM tables AS t

    UNION ALL

    SELECT 'column', t.table_name, a.attname,
           row_number() OVER (PARTITION BY t.oid ORDER BY a.attnum)::integer,
           pg_catalog.jsonb_build_object(
               'type', pg_catalog.format_type(a.atttypid, a.atttypmod),
               'default', pg_catalog.pg_get_expr(d.adbin, d.adrelid),
               'generated', a.attgenerated,
               'not_null', a.attnotnull,
               'identity', CASE a.attidentity
                   WHEN 'a' THEN 'ALWAYS'
                   WHEN 'd' THEN 'BY DEFAULT'
               END
           )
    FROM tables AS t
    JOIN pg_catalog.pg_attribute AS a ON a.attrelid = t.oid
    LEFT JOIN pg_catalog.pg_attrdef AS d ON d.adrelid = a.attrelid AND d.adnum = a.attnum
    WHERE a.attnum > 0 AND NOT a.attisdropped

    UNION ALL

    SELECT CASE c.contype
               WHEN 'p' THEN 'primary_key'
               WHEN 'f' THEN 'foreign_key'
               WHEN 'c' THEN 'check'
               WHEN 'u' THEN 'unique'
           END,
           t.table_name, c.conname, NULL,
           pg_catalog.jsonb_build_object(
               'definition', pg_catalog.pg_get_constraintdef(c.oid),
               'on_delete', delete_rule.action,
               'on_update', update_rule.action,
               'validated', c.convalidated
           )
    FROM tables AS t
    JOIN pg_catalog.pg_constraint AS c ON c.conrelid = t.oid
    LEFT JOIN referential_actions AS delete_rule ON delete_rule.code = c.confdeltype::text
    LEFT JOIN referential_actions AS update_rule ON update_rule.code = c.confupdtype::text
    WHERE c.contype IN ('p', 'f', 'c', 'u')

    UNION ALL

    SELECT 'index', t.table_name, i.relname, NULL,
           pg_catalog.jsonb_build_object(
               'definition', pg_catalog.pg_get_indexdef(i.oid),
               'valid', x.indisvalid
           )
    FROM tables AS t
    JOIN pg_catalog.pg_index AS x ON x.indrelid = t.oid
    JOIN pg_catalog.pg_class AS i ON i.oid = x.indexrelid

    UNION ALL

    SELECT 'category', 'categories', c.name, c.id,
           pg_catalog.jsonb_build_object('description', c.description)
    FROM public.categories AS c
)
SELECT section, table_name, object_name, position, details
FROM snapshot
ORDER BY section COLLATE "C", table_name COLLATE "C",
         position NULLS LAST, object_name COLLATE "C";
