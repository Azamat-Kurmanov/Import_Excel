CREATE SCHEMA core;
CREATE SCHEMA staging;

CREATE TABLE core.source (
    id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,               -- NBK, MF, BNS
    name text NOT NULL
);

CREATE TABLE core.unit (
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       text NOT NULL UNIQUE,         -- KZT_MLN, USD_MLN, PCT
    name       text NOT NULL,
    aliases    text[] NOT NULL DEFAULT '{}'
);

CREATE TABLE core.region (
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    kato       text NOT NULL UNIQUE,         -- 0, 10, 11 … 79
    name       text NOT NULL,
    parent_id  int REFERENCES core.region,
    sort_order int NOT NULL,
    valid_from date,
    valid_to   date,                         -- 51, Южно-Казахстанская
    aliases    text[] NOT NULL DEFAULT '{}'  -- Жетысу, Область Жетісу, Нур-Султан
);

CREATE TABLE core.activity (                 -- отрасли
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    scheme     text NOT NULL,                -- OKED, OKED_OLD, OKONH, AGG
    code       text NOT NULL,                -- A, 05-09, 58, 82300
    name       text NOT NULL,
    parent_id  int REFERENCES core.activity,
    sort_order int NOT NULL,
    aliases    text[] NOT NULL DEFAULT '{}',
    UNIQUE (scheme, code)
);

CREATE TABLE core.period (
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    start_date date NOT NULL,
    end_date   date NOT NULL,
    name       text NOT NULL,
    CHECK (start_date <= end_date),
    UNIQUE (start_date, end_date)
);

CREATE TABLE core.classifier (               -- вид разреза
    id   int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    auto_create boolean NOT NULL DEFAULT false  -- разрешено ли заводить элементы по коду
);

CREATE TABLE core.classifier_item (          -- элемент разреза
    id            int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    classifier_id int  NOT NULL REFERENCES core.classifier,
    code          text NOT NULL,
    name          text NOT NULL,
    parent_id     int REFERENCES core.classifier_item,
    sort_order    int NOT NULL,
    aliases       text[] NOT NULL DEFAULT '{}',
    UNIQUE (classifier_id, code),
    UNIQUE (id, classifier_id)               -- для составного ключа в series_item
);

CREATE TABLE core.indicator (
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       text NOT NULL UNIQUE,         -- GVA, GVA_IFO, LOAN_ISSUED
    name       text NOT NULL,
    comparison text,                         -- PREV_YEAR, SAME_PERIOD_PREV_YEAR, YEAR_2019
    parent_id  int REFERENCES core.indicator
);
CREATE TABLE core.sheet_template (           -- как читать лист
    id        int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code      text NOT NULL UNIQUE,
    source_id int  NOT NULL REFERENCES core.source,
    signature jsonb NOT NULL,                -- признаки распознавания
    rules     jsonb NOT NULL,                -- правила разбора
    priority  int  NOT NULL DEFAULT 100      -- меньше = важнее
);

CREATE TABLE staging.import_file (
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_name    text NOT NULL,
    file_hash    char(64) NOT NULL,          -- SHA-256 содержимого
    stored_path  text NOT NULL,
    release_date date NOT NULL,              -- дата публикации данных
    status       text NOT NULL CHECK (status IN ('loading','loaded','failed')),
    error        text,
    created_at   timestamptz NOT NULL DEFAULT now()
);
-- упавшую загрузку можно повторить, успешную нет
CREATE UNIQUE INDEX import_file_hash_uq
    ON staging.import_file (file_hash) WHERE status <> 'failed';

CREATE TABLE staging.import_sheet (
    id              bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    file_id         bigint NOT NULL REFERENCES staging.import_file ON DELETE CASCADE,
    sheet_no        int  NOT NULL,
    sheet_name      text NOT NULL,
    content_hash    char(64),                -- по ячейкам, без имени листа
    cells_in_file   int,
    cells_loaded    int,
    cells_blank     int,                     -- ячейки из одних пробелов
    merged_ranges   jsonb NOT NULL DEFAULT '[]',
    template_id     int REFERENCES core.sheet_template,
    status          text NOT NULL CHECK (status IN ('loading','verified','duplicate',
                      'needs_template','queued','needs_mapping','done','failed')),
    duplicate_of_id bigint REFERENCES staging.import_sheet,
    result          jsonb,                   -- счётчики из раздела 7.3
    error           text,
    processed_at    timestamptz,
    UNIQUE (file_id, sheet_no)
);
CREATE INDEX import_sheet_queue_ix ON staging.import_sheet (file_id) WHERE status = 'queued';
CREATE INDEX import_sheet_hash_ix  ON staging.import_sheet (content_hash);

CREATE TABLE staging.import_row (
    sheet_id bigint NOT NULL REFERENCES staging.import_sheet ON DELETE CASCADE,
    row_no   int    NOT NULL,
    cells    jsonb  NOT NULL,                -- {"A": "Текущий счет", "C": 366.49}
    indents  jsonb,                          -- {"A": 4}, только ненулевые
    PRIMARY KEY (sheet_id, row_no)
);
CREATE TABLE core.series (                   -- общая часть значений
    id            bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    source_id     int NOT NULL REFERENCES core.source,
    indicator_id  int NOT NULL REFERENCES core.indicator,
    unit_id       int NOT NULL REFERENCES core.unit,
    region_id     int NOT NULL REFERENCES core.region,   -- страна в целом: КАТО 0
    activity_id   int REFERENCES core.activity,          -- NULL: без отраслей
    dimension_key text NOT NULL DEFAULT '',  -- "3:17|5:2", id по возрастанию classifier_id
    UNIQUE NULLS NOT DISTINCT
        (source_id, indicator_id, unit_id, region_id, activity_id, dimension_key)
);
CREATE INDEX series_indicator_ix ON core.series (indicator_id, region_id);

CREATE TABLE core.series_item (              -- остальные разрезы ряда
    series_id     bigint NOT NULL REFERENCES core.series ON DELETE CASCADE,
    classifier_id int NOT NULL,
    item_id       int NOT NULL,
    PRIMARY KEY (series_id, classifier_id),
    FOREIGN KEY (item_id, classifier_id) REFERENCES core.classifier_item (id, classifier_id)
);
CREATE INDEX series_item_item_ix ON core.series_item (item_id);

CREATE TABLE core.observation (              -- ОСНОВНАЯ ТАБЛИЦА
    series_id    bigint NOT NULL REFERENCES core.series,
    period_id    int    NOT NULL REFERENCES core.period,
    amount       numeric,
    mark         text,                       -- '-' или '...', если числа нет
    release_date date   NOT NULL,
    sheet_id     bigint NOT NULL REFERENCES staging.import_sheet,
    cell_ref     text   NOT NULL,            -- C15
    updated_at   timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (series_id, period_id),
    CHECK ((amount IS NULL) <> (mark IS NULL))
);

CREATE TABLE core.observation_history (      -- прежние версии
    id           bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    series_id    bigint NOT NULL,
    period_id    int    NOT NULL,
    amount       numeric,
    mark         text,
    release_date date   NOT NULL,
    sheet_id     bigint NOT NULL,
    cell_ref     text   NOT NULL,
    replaced_at  timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX observation_history_ix ON core.observation_history (series_id, period_id);

CREATE TABLE core.observation_note (         -- причины неосвоения, лист 18
    series_id bigint NOT NULL,
    period_id int    NOT NULL,
    line_no   int    NOT NULL,
    amount    numeric,
    note      text,
    PRIMARY KEY (series_id, period_id, line_no),
    CHECK (amount IS NOT NULL OR note IS NOT NULL),
    FOREIGN KEY (series_id, period_id) REFERENCES core.observation ON DELETE CASCADE
);
CREATE TABLE core.import_issue (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    sheet_id   bigint NOT NULL REFERENCES staging.import_sheet,
    cell_ref   text,
    kind       text NOT NULL CHECK (kind IN
                 ('unknown_label','bad_value','bad_period','conflict','outdated')),
    details    jsonb NOT NULL,
    resolved   boolean NOT NULL DEFAULT false,
    created_at timestamptz NOT NULL DEFAULT now(),
    description text                         -- что это за ошибка, с чем связана и из-за чего
);

CREATE TABLE core.report (
    id         int GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    code       text NOT NULL UNIQUE,
    name       text NOT NULL,
    definition jsonb NOT NULL
);
COMMENT ON SCHEMA staging IS 'Временная зона: данные из Excel в том виде, как они записаны в файле, до проверки и переноса';
COMMENT ON SCHEMA core IS 'Основная зона: справочники, ряды, значения, описания листов и отчётов';

-- staging.import_file
COMMENT ON TABLE staging.import_file IS 'Загруженные файлы Excel. Одна строка = одна попытка загрузки файла. Нужна для защиты от повторной загрузки';
COMMENT ON COLUMN staging.import_file.id IS 'Номер загрузки файла';
COMMENT ON COLUMN staging.import_file.file_name IS 'Имя файла, под которым его загрузили';
COMMENT ON COLUMN staging.import_file.file_hash IS 'Отпечаток содержимого файла (SHA-256). По нему находится тот же файл, даже если его переименовали';
COMMENT ON COLUMN staging.import_file.stored_path IS 'Где лежит сохранённая копия файла';
COMMENT ON COLUMN staging.import_file.release_date IS 'Дата публикации данных. Значение с более поздней датой заменяет прежнее';
COMMENT ON COLUMN staging.import_file.status IS 'Состояние загрузки: loading - идёт, loaded - завершена, failed - ошибка, загрузку можно повторить';
COMMENT ON COLUMN staging.import_file.error IS 'Текст ошибки, если загрузка не удалась';
COMMENT ON COLUMN staging.import_file.created_at IS 'Когда начата загрузка';

-- staging.import_sheet
COMMENT ON TABLE staging.import_sheet IS 'Листы загруженных файлов и ход их обработки. Одна строка = один лист. Служит очередью для фонового обработчика';
COMMENT ON COLUMN staging.import_sheet.id IS 'Номер листа в базе';
COMMENT ON COLUMN staging.import_sheet.file_id IS 'Файл, в котором находится лист (staging.import_file)';
COMMENT ON COLUMN staging.import_sheet.sheet_no IS 'Порядковый номер листа в файле, начиная с 1';
COMMENT ON COLUMN staging.import_sheet.sheet_name IS 'Имя листа в файле. Только для справки: содержимое листа может ему не соответствовать';
COMMENT ON COLUMN staging.import_sheet.content_hash IS 'Отпечаток содержимого ячеек (SHA-256) без имени листа. По нему находятся листы-дубликаты';
COMMENT ON COLUMN staging.import_sheet.cells_in_file IS 'Сколько непустых ячеек на листе в файле';
COMMENT ON COLUMN staging.import_sheet.cells_loaded IS 'Сколько ячеек записано в базу. Должно совпасть с cells_in_file';
COMMENT ON COLUMN staging.import_sheet.cells_blank IS 'Сколько ячеек содержат одни пробелы. Они посчитаны, но не сохранены';
COMMENT ON COLUMN staging.import_sheet.merged_ranges IS 'Список объединённых ячеек листа, например ["D4:G4"]. Нужен для чтения многоуровневой шапки';
COMMENT ON COLUMN staging.import_sheet.template_id IS 'Описание, по которому читается лист (core.sheet_template). Пусто, пока описание не подобрано';
COMMENT ON COLUMN staging.import_sheet.status IS 'Состояние листа: loading - загружается, verified - сверен с файлом, duplicate - повтор, needs_template - нет описания структуры, queued - ждёт обработчика, needs_mapping - есть неизвестные подписи, done - перенесён, failed - ошибка';
COMMENT ON COLUMN staging.import_sheet.duplicate_of_id IS 'Ранее обработанный лист с тем же содержимым. Заполнено только при status = duplicate';
COMMENT ON COLUMN staging.import_sheet.result IS 'Итог переноса: сколько значений добавлено, обновлено, осталось без изменений, разошлось с другими листами';
COMMENT ON COLUMN staging.import_sheet.error IS 'Текст ошибки или причина, по которой лист ждёт человека';
COMMENT ON COLUMN staging.import_sheet.processed_at IS 'Когда завершена обработка листа';

-- staging.import_row
COMMENT ON TABLE staging.import_row IS 'Строки листов Excel как есть. Одна строка таблицы = одна строка Excel. Строки обработанных листов удаляются через 90 дней';
COMMENT ON COLUMN staging.import_row.sheet_id IS 'Лист, которому принадлежит строка (staging.import_sheet)';
COMMENT ON COLUMN staging.import_row.row_no IS 'Номер строки в Excel';
COMMENT ON COLUMN staging.import_row.cells IS 'Непустые ячейки строки: буква столбца и значение, например {"A": "Текущий счет", "C": 366.49}';
COMMENT ON COLUMN staging.import_row.indents IS 'Отступы текста в ячейках, например {"A": 4}. По ним видна вложенность статей. Пусто, если отступов нет';

-- core.source
COMMENT ON TABLE core.source IS 'Справочник источников данных: Национальный банк, Министерство финансов, Бюро национальной статистики';
COMMENT ON COLUMN core.source.id IS 'Номер источника';
COMMENT ON COLUMN core.source.code IS 'Короткий код источника: NBK, MF, BNS';
COMMENT ON COLUMN core.source.name IS 'Полное название источника';

-- core.unit
COMMENT ON TABLE core.unit IS 'Справочник единиц измерения. Значения хранятся в единице источника и не пересчитываются';
COMMENT ON COLUMN core.unit.id IS 'Номер единицы измерения';
COMMENT ON COLUMN core.unit.code IS 'Короткий код единицы: KZT_MLN, USD_MLN, PCT';
COMMENT ON COLUMN core.unit.name IS 'Название единицы, например «млн тенге»';
COMMENT ON COLUMN core.unit.aliases IS 'Другие написания этой единицы в файлах. По ним единица узнаётся при импорте';

-- core.region
COMMENT ON TABLE core.region IS 'Справочник регионов по КАТО: страна в целом, области, города республиканского значения';
COMMENT ON COLUMN core.region.id IS 'Номер региона в базе (это не код КАТО)';
COMMENT ON COLUMN core.region.kato IS 'Код КАТО. 0 - Республика Казахстан в целом';
COMMENT ON COLUMN core.region.name IS 'Название региона';
COMMENT ON COLUMN core.region.parent_id IS 'Вышестоящий регион (core.region). Пусто у страны в целом';
COMMENT ON COLUMN core.region.sort_order IS 'Порядок вывода в отчётах';
COMMENT ON COLUMN core.region.valid_from IS 'С какой даты регион существует. Пусто, если ограничения нет';
COMMENT ON COLUMN core.region.valid_to IS 'До какой даты регион существовал. Пусто, если он действует, заполнено, например, у Южно-Казахстанской области';
COMMENT ON COLUMN core.region.aliases IS 'Другие написания региона в файлах: Жетысу, Область Жетісу. По ним регион узнаётся при импорте';

-- core.activity
COMMENT ON TABLE core.activity IS 'Справочник отраслей (видов экономической деятельности) по нескольким схемам кодов';
COMMENT ON COLUMN core.activity.id IS 'Номер отрасли в базе';
COMMENT ON COLUMN core.activity.scheme IS 'Схема кодов: OKED - действующий ОКЭД, OKED_OLD - прежний ОКЭД, OKONH - старый ОКОНХ, AGG - укрупнённые группы (товары, услуги, промышленность)';
COMMENT ON COLUMN core.activity.code IS 'Код отрасли внутри схемы: A, 05-09, 58, 82300';
COMMENT ON COLUMN core.activity.name IS 'Название отрасли';
COMMENT ON COLUMN core.activity.parent_id IS 'Вышестоящая отрасль (core.activity). Пусто у верхнего уровня';
COMMENT ON COLUMN core.activity.sort_order IS 'Порядок вывода в отчётах';
COMMENT ON COLUMN core.activity.aliases IS 'Другие написания отрасли в файлах. По ним отрасль узнаётся при импорте';

-- core.period
COMMENT ON TABLE core.period IS 'Справочник периодов: месяц, квартал, год, нарастающий итог или дата. Вид периода виден из дат начала и конца';
COMMENT ON COLUMN core.period.id IS 'Номер периода';
COMMENT ON COLUMN core.period.start_date IS 'Первый день периода. Для данных на дату равен end_date. У нарастающего итога это 1 января';
COMMENT ON COLUMN core.period.end_date IS 'Последний день периода';
COMMENT ON COLUMN core.period.name IS 'Название для отчётов: «II квартал 2025», «на 1 марта 2026»';

-- core.classifier
COMMENT ON TABLE core.classifier IS 'Виды дополнительных разрезов, кроме региона и отрасли: статья платёжного баланса, срок кредита, валюта, размер предприятия. Новый разрез = новая строка, а не новый столбец';
COMMENT ON COLUMN core.classifier.id IS 'Номер разреза';
COMMENT ON COLUMN core.classifier.code IS 'Короткий код разреза: BOP_ITEM, LOAN_TERM, CURRENCY';
COMMENT ON COLUMN core.classifier.name IS 'Название разреза';
COMMENT ON COLUMN core.classifier.auto_create IS 'Можно ли при импорте добавлять новые элементы автоматически. true только у статей бюджета, остальные элементы добавляет человек';

-- core.classifier_item
COMMENT ON TABLE core.classifier_item IS 'Элементы разрезов: конкретные статьи, сроки, валюты, размеры предприятий. Могут образовывать дерево';
COMMENT ON COLUMN core.classifier_item.id IS 'Номер элемента';
COMMENT ON COLUMN core.classifier_item.classifier_id IS 'Разрез, к которому относится элемент (core.classifier)';
COMMENT ON COLUMN core.classifier_item.code IS 'Код элемента внутри разреза. У статей бюджета это раздел и путь кодов через косую черту';
COMMENT ON COLUMN core.classifier_item.name IS 'Название элемента';
COMMENT ON COLUMN core.classifier_item.parent_id IS 'Вышестоящий элемент (core.classifier_item). Пусто у верхнего уровня';
COMMENT ON COLUMN core.classifier_item.sort_order IS 'Порядок вывода в отчётах';
COMMENT ON COLUMN core.classifier_item.aliases IS 'Другие написания элемента в файлах. По ним элемент узнаётся при импорте';

-- core.indicator
COMMENT ON TABLE core.indicator IS 'Справочник показателей: что измеряется (ВВП, валовая добавленная стоимость, выданные кредиты)';
COMMENT ON COLUMN core.indicator.id IS 'Номер показателя';
COMMENT ON COLUMN core.indicator.code IS 'Короткий код показателя: GVA, GVA_IFO, LOAN_ISSUED';
COMMENT ON COLUMN core.indicator.name IS 'Название показателя';
COMMENT ON COLUMN core.indicator.comparison IS 'С чем сравнивает индекс: PREV_YEAR - предыдущий год, SAME_PERIOD_PREV_YEAR - тот же период прошлого года, YEAR_2019 - 2019 год. Пусто, если показатель не индекс';
COMMENT ON COLUMN core.indicator.parent_id IS 'Вышестоящий показатель (core.indicator). Пусто у верхнего уровня';

-- core.sheet_template
COMMENT ON TABLE core.sheet_template IS 'Описания структуры листов: как узнать лист и как его прочитать. Новый вид листа = новая строка, таблицы не меняются';
COMMENT ON COLUMN core.sheet_template.id IS 'Номер описания';
COMMENT ON COLUMN core.sheet_template.code IS 'Короткий код описания';
COMMENT ON COLUMN core.sheet_template.source_id IS 'Источник, который публикует такие листы (core.source)';
COMMENT ON COLUMN core.sheet_template.signature IS 'Признаки, по которым узнаётся лист: какие тексты должны и не должны быть в его начале';
COMMENT ON COLUMN core.sheet_template.rules IS 'Правила чтения: где шапка, где данные, в каких строках и столбцах период, регион, отрасль и другие разрезы';
COMMENT ON COLUMN core.sheet_template.priority IS 'Чьё значение остаётся, если листы за одну дату расходятся. Меньше число = важнее лист';

-- core.series
COMMENT ON TABLE core.series IS 'Ряды: общая часть значений, записанная один раз. Одна строка = одно сочетание источника, показателя, единицы, региона, отрасли и других разрезов. Сами числа лежат в core.observation';
COMMENT ON COLUMN core.series.id IS 'Номер ряда';
COMMENT ON COLUMN core.series.source_id IS 'Источник данных (core.source)';
COMMENT ON COLUMN core.series.indicator_id IS 'Показатель (core.indicator)';
COMMENT ON COLUMN core.series.unit_id IS 'Единица измерения (core.unit)';
COMMENT ON COLUMN core.series.region_id IS 'Регион (core.region). Для данных по стране указан регион с КАТО 0';
COMMENT ON COLUMN core.series.activity_id IS 'Отрасль (core.activity). Пусто, если показатель не делится по отраслям';
COMMENT ON COLUMN core.series.dimension_key IS 'Служебный ключ остальных разрезов вида «разрез:элемент|разрез:элемент». Не даёт создать один ряд дважды. Для чтения удобнее core.series_item';

-- core.series_item
COMMENT ON TABLE core.series_item IS 'Дополнительные разрезы ряда: срок, валюта, статья и другие. Одна строка = один разрез одного ряда';
COMMENT ON COLUMN core.series_item.series_id IS 'Ряд (core.series)';
COMMENT ON COLUMN core.series_item.classifier_id IS 'Вид разреза (core.classifier). У ряда не больше одного элемента каждого вида';
COMMENT ON COLUMN core.series_item.item_id IS 'Элемент разреза (core.classifier_item)';

-- core.observation
COMMENT ON TABLE core.observation IS 'Основная таблица: действующие значения показателей. Одна строка = одно число одного ряда за один период. Числа записаны как в файле, без пересчёта';
COMMENT ON COLUMN core.observation.series_id IS 'Ряд, к которому относится значение: что, где и в каком разрезе измерено (core.series)';
COMMENT ON COLUMN core.observation.period_id IS 'Период или дата значения (core.period)';
COMMENT ON COLUMN core.observation.amount IS 'Число из файла без изменений. Пусто, если вместо числа стоит отметка';
COMMENT ON COLUMN core.observation.mark IS 'Отметка источника вместо числа: «-» или «...». Пусто, если число есть';
COMMENT ON COLUMN core.observation.release_date IS 'Дата последней публикации, в которой встретилось это значение';
COMMENT ON COLUMN core.observation.sheet_id IS 'Лист последней публикации, в которой встретилось это значение (staging.import_sheet)';
COMMENT ON COLUMN core.observation.cell_ref IS 'Адрес ячейки на листе, например C15. По нему число можно найти в исходном файле';
COMMENT ON COLUMN core.observation.updated_at IS 'Когда значение записано или заменено в базе';

-- core.observation_history
COMMENT ON TABLE core.observation_history IS 'Прежние значения, которые заменила более новая публикация. Одна строка = одна прежняя версия';
COMMENT ON COLUMN core.observation_history.id IS 'Номер записи истории';
COMMENT ON COLUMN core.observation_history.series_id IS 'Ряд, к которому относилось значение (core.series)';
COMMENT ON COLUMN core.observation_history.period_id IS 'Период значения (core.period)';
COMMENT ON COLUMN core.observation_history.amount IS 'Прежнее число. Пусто, если вместо числа стояла отметка';
COMMENT ON COLUMN core.observation_history.mark IS 'Прежняя отметка вместо числа: «-» или «...»';
COMMENT ON COLUMN core.observation_history.release_date IS 'Дата публикации прежнего значения';
COMMENT ON COLUMN core.observation_history.sheet_id IS 'Лист, из которого было взято прежнее значение (staging.import_sheet)';
COMMENT ON COLUMN core.observation_history.cell_ref IS 'Адрес ячейки прежнего значения';
COMMENT ON COLUMN core.observation_history.replaced_at IS 'Когда значение заменено новым';

-- core.observation_note
COMMENT ON TABLE core.observation_note IS 'Пояснения к значениям: причины неосвоения трансфертов и суммы по каждой причине. У одного значения может быть несколько пояснений';
COMMENT ON COLUMN core.observation_note.series_id IS 'Ряд поясняемого значения (вместе с period_id указывает на core.observation)';
COMMENT ON COLUMN core.observation_note.period_id IS 'Период поясняемого значения (core.period)';
COMMENT ON COLUMN core.observation_note.line_no IS 'Порядковый номер пояснения у этого значения, начиная с 1';
COMMENT ON COLUMN core.observation_note.amount IS 'Сумма, которую объясняет эта причина. Пусто, если сумма в файле не указана';
COMMENT ON COLUMN core.observation_note.note IS 'Текст причины из файла. Пусто, если указана только сумма';

-- core.import_issue
COMMENT ON TABLE core.import_issue IS 'Журнал замечаний при переносе: неизвестные подписи, нечитаемые значения, расхождения между листами';
COMMENT ON COLUMN core.import_issue.id IS 'Номер замечания';
COMMENT ON COLUMN core.import_issue.sheet_id IS 'Лист, на котором найдено замечание (staging.import_sheet)';
COMMENT ON COLUMN core.import_issue.cell_ref IS 'Адрес ячейки. Пусто, если замечание относится ко всему листу';
COMMENT ON COLUMN core.import_issue.kind IS 'Вид замечания: unknown_label - неизвестная подпись, bad_value - значение не читается, bad_period - период не распознан, conflict - листы за одну дату расходятся, outdated - в базе уже есть более новое значение';
COMMENT ON COLUMN core.import_issue.details IS 'Подробности: текст подписи или оба расходящихся значения';
COMMENT ON COLUMN core.import_issue.resolved IS 'Разобрано ли замечание: true - да, false - ещё нет';
COMMENT ON COLUMN core.import_issue.created_at IS 'Когда найдено замечание';
COMMENT ON COLUMN core.import_issue.description IS 'Описание ошибки на русском языке: показатель, регион, период, листы и ячейки, разница и причина';

-- core.report
COMMENT ON TABLE core.report IS 'Описания отчётов: какие данные выбрать и как расставить их по строкам и столбцам широкой таблицы. Сами числа здесь не хранятся';
COMMENT ON COLUMN core.report.id IS 'Номер отчёта';
COMMENT ON COLUMN core.report.code IS 'Короткий код отчёта, по нему отчёт вызывается из командной строки';
COMMENT ON COLUMN core.report.name IS 'Название отчёта';
COMMENT ON COLUMN core.report.definition IS 'Описание отчёта: отбор данных, строки, столбцы, их порядок и подписи';

