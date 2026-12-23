---
id: "l3-article-detail"
level: "L3"
eyebrow: "Уровень 3 · Компонент"
nav: "Статья: генерация и проверка"
group: "Выпуск"
---

## Статья: досье, автор, проверка, редактор, доставка

Процесс простыми словами — в [Сценарии 3](#l2-article). Почему так — [ADR-0005](#adr-0005), [ADR-0006](#adr-0006), [ADR-0003](#adr-0003). Редакционный контракт — `AGENTS.md` §0.3–§0.9 в корне репозитория.

::: tldr
**TL;DR для разработчика.** Та же цепочка задач, что у дайджеста ([Заявка на выпуск](#l3-readiness-detail), [дайджест](#l3-digest-detail)), но `generate_publication` для типов статьи вызывает `_generate_article_with_run_retry` → `ArticleGenerator.generate_from_frozen_input`. Внутри: план покрытия → проекция материала → досье автора → один вызов автора → подготовка → `assess_article_draft` → до 2 вызовов `ArticleEditor` → `ArticleFinalizer`. Отказ проверки (`validation_failed`, `quality_failed`) повторяет весь прогон один раз. После принятия создаются страница Telegra.ph и обложка, затем пост в канал.
:::

### Полная последовательность

```mermaid
sequenceDiagram
    participant Gen as 📰 generate_publication
    participant Adp as 🧩 EventEditorialAdapter
    participant AG as ✍️ ArticleGenerator
    participant LLM as ✨ OpenRouter
    participant Fin as 🛡️ assess и ArticleFinalizer
    participant TP as 📄 Telegra.ph
    participant DB as 🗄️ PostgreSQL
    Gen->>DB: FrozenEditorialInput, status=generating
    Gen->>Adp: ArticleEditorialContext из publication_inputs
    Adp-->>Gen: ArticleSupport с provenance, карточки сюжетов
    loop не больше 2 прогонов при validation_failed или quality_failed
        Gen->>AG: generate_from_frozen_input
        AG->>AG: план покрытия, проекция материала, композиция
        AG->>AG: досье автора не больше 999999 символов
        AG->>LLM: один вызов автора, общий дедлайн прогона
        alt ответ непригоден
            AG->>LLM: тот же запрос в следующий неиспользованный слот
        end
        AG->>AG: prepare_article_draft
        AG->>Fin: assess_article_draft
        loop не больше 2 вызовов редактора
            AG->>LLM: ArticleEditor с разрешёнными блоками и опорами
            AG->>Fin: полная переоценка точного кандидата
        end
        AG->>Fin: backstop одного предложения и finalize
        Fin-->>Gen: заголовок, лид, тело или ArticlePublicationRejected
    end
    Gen->>TP: create_page
    Gen->>LLM: промпт и изображение обложки
    Gen->>DB: publications с telegraph_url, photo_path, article_claim_trace
    Gen->>DB: defer prepare_delivery_payloads
```

### Trigger (Триггер)

Плановая заявка `daily_article` в 21:15 по `Europe/Kyiv` или `weekly_article` по воскресеньям в 19:00 — в этот день ежедневная статья не создаётся (`due_publication_actions`). Ручной запуск — команда `/article` (окно 24 ч).

### Input (Входные данные и контракты)

- **Кандидаты** — как у дайджеста: сюжеты окна с решением Gate `KEEP` и `scope_class ∈ {LOCAL, DIRECT_IMPACT}`. Отбор для статьи возвращает короткий список приоритетов; остальные сюжеты получают `brief`, а не исключение. Больше 200 кандидатов (`ARTICLE_AI_SELECTION_MAX_CANDIDATES`) — сразу эвристический отбор.
- **`ArticleSupport`** — единица материала: id опоры, нормализованный факт, исходный `source_text`, вид свидетельства, `publication_use`, роль источника, id фрагментов и сообщений, время, временная роль, подача; необязательная подсказка темы из `service_access.service_state` (только точные ключи: `water_supply` → `water`, `power_supply` → `power` и т. д.).
- **Окно:** `lookback_hours` 24 для ежедневной, 168 для недельной (`resolve_publication_lookback_hours`). Для `daily_article` и типов дайджеста начало окна — `max(source_cutoff_at − lookback, source_cutoff_at предыдущего succeeded выпуска того же издания и типа)`. Превью-прогоны (dry-run) в эту цепочку не входят. Значение фиксируется при запечатывании в `publication_runs.metadata["publication_window"]` (`PublicationRepository.ensure_run_publication_window`), повтор использует его. `PublicationWindow.lookback_start` строится от того же начала. Недельная статья (скользящие 168 ч) и периодические итоги цепочку не используют.

### Processing (что не видно на диаграмме)

- **План покрытия** (`build_article_coverage_plan`): глубина `DEVELOP` / `WEAVE` / `BRIEF` и якорные детали. Для недели — `cluster_stories_into_threads` и `build_longitudinal_coverage_plan`, плюс уже вышедшие публикации недели (`query_anchor_publications`).
- **Проекция материала** (`project_article_material`): контакты, ссылки бронирования и прайс-листы убираются из текста для автора; опора, у которой после этого не осталось текста, не показывается. Сюжет убирается, только если пусты все его не-вопросные опоры `PUBLISH`. Исходные опоры и provenance сохраняются.
- **Досье** (`build_article_writer_input`): сначала справка по полям и полный список цитируемых фактов, затем навигация по композиции, география, счётчики и список разрешённых цитат. Строки-границы материала экранируются внутри досье. Сначала пробуется полная форма; если она длиннее 999 999 символов — компактная, без потери фактов, id и provenance; если не влезает и она — отказ до вызова модели.
- **Предыдущий выпуск** (`previously_published`): опора, все фрагменты которой процитированы предыдущей успешной ежедневной статьёй (`publications.metadata.claim_trace[*].fragment_ids`), получает флаг. Проекция материала (`project_article_material`) убирает её из текста автора с причиной `previously_published` и действием `SUPPRESS_PROMOTION_ONLY`; опора остаётся в provenance. Сюжет, у которого не осталось другого цитируемого материала, исключается из материала статьи с той же причиной (`previously_published_story_ids`). Это проверка наличия материала, а не eligibility. Дайджест флаг не использует ([ADR-0009](#adr-0009)).
- **Поля досье о людях и времени:** у каждой опоры `sent_at` — время отправления сообщения в локальной зоне издания (в блоке времени записи, `d.s`); `speaker` (алиас `S1`, `S2`…), `reply_to_speaker` (алиас автора родительского сообщения ответа) и `speaker_gender` (`f`, `m` или `unknown` по собственному тексту автора). Внутренние ключи авторов и `author_external_id` в досье не попадают. Для точных терминов издания добавляется `canonical_terms` (вариант и каноническое написание). Подготовка статьи и санитайзер дайджеста заменяют вариант на каноническую форму вне прямой речи; короткое название в кавычках («Онэт») — типографика, а не цитата, и тоже исправляется. Улица с несколькими названиями (`street_name_unification` в профиле: «Центральная», «Карла Маркса», «Тверская») получает в тексте одно название. Падеж берётся из слова «улица» или предлога перед названием. Без них название не меняется. Валидатор прогоняет текст источника через ту же замену, поэтому «на Центральной» в прозе подтверждается источником «на Карла Маркса». Проверка названий в кавычках (`quoted_term`) сверяет каноническое написание и с вариантом из источника (`terminology_variant_spellings`). Совет `context_theme_hint` — тема родительского сообщения или сюжета, когда у опоры нет своей, навигация без статуса факта.
- **Ранний отказ:** если у окна нет ни одной текущей опоры `PUBLISH`, на которую мог бы опереться заголовок или лид, — `global_incompleteness` без вызова модели.
- **Ответ автора:** непригодным считается только пустой или неразборчивый ответ без прозы, а также отказ или служебное сообщение целиком (`chat_completion_with_acceptance`). Тогда тот же запрос один раз уходит в следующий неиспользованный слот. Короткий текст, нет заголовка или лида, низкое покрытие — не повод для замены: это находки для редактора.
- **Опоры заголовка** (`_ground_draft_in_coverage_plan`): автор не указывает опоры, код подбирает их по общим словам. Старая опора (`HISTORICAL_CONTEXT`) отбрасывается, если все её совпавшие слова и числа есть и в опорах текущего окна. Если деталь заголовка известна только из старой опоры, эта опора остаётся. Тогда `HISTORICAL_CONTEXT_UNFRAMED` блокирует заголовок без маркера продолжения.
- **Подготовка** (`prepare_article_draft`): нормализация уже подтверждённой атрибуции, пометка «район не указан» для «частного сектора», кавычки вокруг названий заведений, замена «в чатах», «перекличка», «в комментариях» на нейтральные формулировки (`article_kitchen.py`), а также местное управление названиями вне прямой речи: «на Стекловолокно» и «на Пролетарском» (`normalize_edition_place_government`). Цитаты не меняются, абзацы не удаляются.
- **День недели и дата** (`article_calendar.py`): модели называют день недели по памяти и часто берут календарь прошлого года. Поэтому досье содержит блок `CALENDAR` с днями окна, а для длинного окна — только с понедельниками. После ответа код сверяет пары «день недели + дата» вне цитат. Если дату подтверждает процитированная опора, код исправляет день недели. Если не подтверждает, ошибиться могла сама дата: текст остаётся, а редактор получает `WEEKDAY_DATE_MISMATCH`. Число без месяца («15-го») проверяется только в окне до 14 дней.
- **Слова из источника** (`source_language.py`): закрытый список замен для слов, которые модель переписала с украинского («водогон» → «водопровод», «залякивание» → «запугивание»), и для термина «переврезка». Цитаты не меняются. Тот же список применяет санитайзер дайджеста. Правки редактора проходят обе замены (`repair_reader_wording`).
- **Имена объектов** (`object_names` в профиле города): у водовода может быть имя, похожее на улицу. Код пишет такое имя в кавычках после слова «водовод» и убирает лишние слова: «водовода на улице Самотёк» → «водовода «Самотёк»». Ту же замену делает санитайзер дайджеста. Если слова «водовод» рядом нет, «на Самотёк» остаётся блокером `NON_PLACE_NAME_AS_PLACE`.
- **Редактор** (`ArticleEditor.edit_draft`): правки текста по блокам и структурные операции `MOVE` (перенос абзаца без изменений), `RECOMPOSE` (замена разрешённых абзацев), `CREATE_SECTION` (только если нет подходящего раздела). Идентификаторы блоков действуют один проход и привязаны к отпечатку всего черновика. Все структурные операции ответа применяются атомарно; если полная переоценка нашла новую блокирующую находку или не смогла сопоставить её с изменённым блоком — откат всего пакета. Утверждения переписанного текста заново сопоставляются только с явно разрешёнными опорами. Редактор может заменить выдуманную цитату точными словами из разрешённой опоры (`_is_exact_source_quote`). Изменить или укоротить точную цитату он не может: такая правка отклоняется как `direct_quote_words_changed`. Если правка абзаца убрала единственный текст о подтеме заголовка, подтема удаляется из заголовка (`_drop_orphaned_heading_topics`). Когда откатывается весь пакет текстовых правок, в лог пишутся коды и блоки новых находок.
- **Backstop:** блокирующая фактическая находка, указывающая на абзац, может быть снята удалением одного названного предложения; `PHANTOM_HEADING_TOPIC` — удалением подтемы после двоеточия в заголовке. Если подтема осталась без текста из-за удалённого предложения, она удаляется вместе с ним. Затем — полная переоценка; итог `sentence_trim_accepted` или `sentence_trim_rejected`.
- **Финализация** (`ArticleFinalizer`): шлюз на точном проверенном кандидате, без удаления цитат и абзацев; рендер сохраняет формулировки.

### Validation (Валидация)

Две независимые группы находок:

<div class="tw">

| Группа | Кто решает | Блокируют публикацию | Примеры кодов |
| --- | --- | --- | --- |
| Evidence Boundary | `article_validator.py` | Да, если остались после редактора | `UNSUPPORTED_CONCRETE_CLAIM`, `UNSUPPORTED_PROPER_NAME`, `UNSUPPORTED_CAUSAL_RELATION`, `UNSUPPORTED_MECHANISM`, `UNSUPPORTED_DIRECT_QUOTE`, `QUESTION_CONTEXT_OVERCLAIM`, `UNSUPPORTED_PROXIMITY_RELATION`, `CHAT_KITCHEN_LEAK`, `UNKNOWN_SUPPORT_ID`, `CONCRETE_VALUE_MISBOUND` (значение времени, даты, числа или длительности принадлежит другому источнику или другой службе или месту), `SPEAKER_MULTIPLICITY_MISMATCH` («другой житель» без второго автора), `HISTORICAL_PRESENTED_AS_CURRENT` (прошлое событие с маркером текущего момента), `RELATIVE_TIME_MISDATED` («сегодня»/«вчера» не совпадает с днём отправления источника) |
| Качество для читателя — блокирующие | `article_quality_policy.py` | Да | `CONTRADICTORY_SERVICE_STATE`, `CONSECUTIVE_DIRECT_SPEECH_ROLL`, `ARTICLE_PLACE_AREA_MISMATCH`, `HEADING_AREA_MISMATCH`, `NON_PLACE_NAME_AS_PLACE`, `UNEXPECTED_SCRIPT_IN_TEXT`, `OVERLOADED_ROSTER_PARAGRAPH`, `MULTI_SENTENCE_ADDRESS_STATUS_ROSTER`, `DIRECTORY_TIMETABLE_SECTION` |
| Качество для читателя — правки | `article_quality_policy.py` | Нет: редактору или диагностика | `QUOTE_ROLL_PARAGRAPH`, `HEADING_AREA_SCOPE`, `LOCAL_PLACE_GOVERNMENT`, `WEEKDAY_DATE_MISMATCH`, `THEME_MISMATCHED_SECTION`, `COLLOQUIAL_AUTHOR_PROSE`, `PRIVATE_SECTOR_AREA_UNSPECIFIED`, `REPEATED_CENTRAL_THESIS`, `MISSING_DEVELOP_STORY` (только «готовность неполная»), `RELATIVE_TIME_COPIED`, `REDUNDANT_PARAGRAPH`, `UNSUPPORTED_OFFICIAL_ACCOUNT`, `CLOSING_RECAP`, `UNFRAMED_CONFLICTING_ACCOUNTS`, `ORDINAL_DURATION_INFLATED`, `HEDGE_DROPPED`, `PLURAL_SOURCE_INFLATION`, `UNSUPPORTED_SPEAKER_GENDER`, `QUOTE_STARTS_AFTER_MASK`, `PROFANITY_IN_ARTICLE` |

</div>

Backstop одного предложения (`_SENTENCE_TRIM_CODES`) снимает только блокирующие находки, указывающие на абзац: `MISSING_CLAIM_SUPPORT`, `UNSUPPORTED_CLAIM_ATOM`, `UNSUPPORTED_DIRECT_QUOTE`, `UNSUPPORTED_CONCRETE_CLAIM`, `UNSUPPORTED_PROPER_NAME`, `UNSUPPORTED_CRITICAL_TERM`, `CONCRETE_VALUE_MISBOUND`, `SPEAKER_MULTIPLICITY_MISMATCH`, `HISTORICAL_PRESENTED_AS_CURRENT`, `RELATIVE_TIME_MISDATED`. Предложение находится по пробе: тексту атома или `claim_text`. Если проба не совпала ни с одним предложением, backstop ищет первое предложение с критическим понятием из находки (`critical_concepts`). Если и это не помогло, или удаление опустошило бы абзац, находка остаётся нерешённой. В лог `ArticleEditor` пишется причина по каждой такой находке (`probe_no_sentence_match`, `paragraph_would_empty` и др.) без текста статьи. Оставшиеся предложения сохраняют Claim Atoms писателя (`_claims_for_kept_sentences`): атом уходит вместе с удалённым предложением или при равном совпадении с ним, а оставшееся предложение без атома получает собственный текст как атом. `CONCRETE_VALUE_NOT_EVALUATED` — диагностика без блокировки; она попадает в `ArticleValidationResult.not_evaluated`, но в метаданные публикации статьи не записывается ([Риски](#l3-risks)). Код качества, которого нет в реестре `_POLICIES`, — ошибка конфигурации, а не безопасная находка. Написание сверяется со свёрткой регистра, `ё/е`, украинских пар букв и апострофов; неизвестные имена, числа и слова цитат по-прежнему блокируют. Температура («−26 градусов», «минус 26 градусов») блокируется, если ни один источник не называет эту температуру: голое число из другой фразы («2006 год … - 26») её не подтверждает.

### Output (Выходные данные и изменение состояния)

- `publications`: заголовок, лид, тело в Markdown; `metadata.telegraph_url`, `photo_path`, `image_prompt`, `image_prompt_slot`, `image_reference_files`, `article_claim_trace` (привязка утверждений к опорам).
- `publication_generation_attempts`: попытки автора и редактора с исходом ответа (`writer_response_disposition`) и исходами блоков.
- **Пост в канале** (`_render_payload`): при обложке — фото с подписью (заголовок и лид, не больше 1000 символов), при ссылке Telegra.ph — кнопка «⚡️ Читать статью полностью». Для недели и итогов периода — плашка «ИТОГИ НЕДЕЛИ» и т. п. и дополнительная доставка `telegraph`.
- **Обложка:** модель пишет описание сцены по тексту статьи с учётом визуальных заметок профиля издания. Слоты пробуются по порядку: слоты Google, если задан `GEMINI_MODEL`, затем модели из `OPENROUTER_MODEL`, основная и запасные. Один слот получает до `IMAGE_PROMPT_SLOT_TIMEOUT_SECONDS` = 120 с. Все слоты вместе получают до `IMAGE_PROMPT_BUDGET_SECONDS` = 240 с. Новый слот не запускается, если от общего срока осталось меньше `IMAGE_PROMPT_MIN_SLOT_SECONDS` = 30 с. Если ни один слот не ответил текстом, код берёт постоянное нейтральное описание улицы. Метка слота, написавшего описание, записывается в `image_prompt_slot`; для постоянного описания это `static_fallback`. Затем модель `OPENROUTER_IMAGE_MODEL` рисует изображение. Файл сохраняется в `data/articles`.
- **Фото города для обложки:** библиотека лежит в `data/city_profiles/<slug>_refs/` (`manifest.yaml`: файл, категория, сезон, автор, лицензия, источник). Код выбирает категорию по словам описания сцены (`reference_category_for_scene`). Для интерьера фото не нужны. Если категорию определить нельзя, выбирается улица. Из категории берутся до `STYLE_REFERENCE_LIMIT` = 2 фото. Выбор зависит от описания и заголовка статьи: одна и та же пара даёт те же фото, а постоянное описание с разными заголовками получает разные. Фото уходят модели вместе с описанием и вводной `STYLE_REFERENCE_PREAMBLE`: брать из них тип застройки, материалы, цвета и зелень, но не копировать здания, надписи, людей, сезон и свет. Имена файлов записываются в `image_reference_files`. К каждому описанию сцены код добавляет `IMAGE_TEXT_LANGUAGE_RULE`: жилые дома без надписей и номеров, вывеска на русском допустима только у магазина или учреждения, которому посвящена сцена. Режим правки исходного фото (`reference_image_bytes`) фото города не получает. Код: `src/image_generator.py`.

### Constraints (Ограничения)

<div class="tw">

| Что | Значение | Где задаётся |
| --- | --- | --- |
| Дедлайн одного прогона | 2400 с; итоги периода — 10 800 с | `article.article_generation_timeout_seconds`, `article.period_review_generation_timeout_seconds` |
| Прогоны | 2 (повтор только при `validation_failed`, `quality_failed`) | `ARTICLE_RUN_MAX_ATTEMPTS`, `ARTICLE_RUN_RETRY_REASONS` |
| Ответы автора | до 2 непустых (второй — только при непригодном первом) | `chat_completion_with_acceptance` |
| Вызовы редактора | 2 (настройка 3 ограничивается двумя) | `min(article_editor_max_attempts, 2)` |
| Ответ автора | до 131 072 токенов | `article.editorial_writer_max_output_tokens` |
| Ответ редактора | до 32 768 токенов | `ArticleEditor.max_output_tokens` |
| Досье | 1 966 080 символов: (1 048 576 токенов окна − 65 536 токенов ответа) × 2 символа на токен | `article_writer_context.py` |
| Пакеты опор редактора | 64 пакета, 32 000 символов всего, 4 000 на пакет | `_MAX_EDITOR_SUPPORTS`, `_MAX_EDITOR_SUPPORT_CONTEXT_CHARS`, `_MAX_EDITOR_SUPPORT_PACKET_CHARS` |
| Слова | мягкая цель до `min(article_max_words, hard_max_words)`, сейчас 2400 | `publication_editorial.article_max_words`, `article_length.py` |
| Разделы | до 8 | `publication_editorial.article_max_sections` |

</div>

Профиль длины (`derive_article_length_profile`): «тонкий» день — не больше 4 сюжетов или 8 опор `PUBLISH`, «стандартный» — до 10 сюжетов или 24 опор, иначе «насыщенный». Счётчики богатства композиции — контекст для автора, не квота и не шлюз.

### Версии логики

`ARTICLE_WRITER_CONTEXT_VERSION = "event-article-context-v8-calendar"` (досье), `ARTICLE_READER_QUALITY_VERSION = "article-reader-quality-v16-links-and-recap"` (реестр качества), `ARTICLE_NARRATIVE_PROMPT_VERSION = "event-article-narrative-v19-separate-reports"` (промпт автора). Версии записываются в метаданные попыток и публикации. Смена версии не переписывает уже вышедшие статьи; сравнение «до/после» на замороженном прогоне проверяет только текущий код.

### Failure scenarios (Сценарии ошибок и обработка сбоев)

<div class="tw">

| `reason` | `error_kind` | Когда | Что дальше |
| --- | --- | --- | --- |
| `validation_failed` | `article_validation_rejected` | Блокирующая находка Evidence Boundary осталась после редактора и backstop | Повтор прогона; второй отказ — заявка `failed`, уведомление |
| `quality_failed` | `article_quality_rejected` | Блокирующая находка качества осталась | То же |
| `writer_failed` | `article_writer_rejected` | Автор не дал пригодного ответа | Без повтора прогона: заявка `failed`, уведомление |
| `global_incompleteness` | `article_global_incompleteness_rejected` | Нет опоры для заголовка и лида | Без вызова модели: заявка `failed`, уведомление |

</div>

- **Telegra.ph не создался:** предупреждение в логе, статья публикуется без ссылки.
- **Обложка не создалась:** статья публикуется без неё. Администраторы (`admin_user_ids`) получают в Telegram одно сообщение с причиной, например `HTTP 402, Insufficient credits` (`_alert_missing_cover`, `src/publication/generation.py`). Баланс OpenRouter отдельно не проверяется.
- **Сбой провайдера или таймаут до пометки run как `failed`** — задача повторяется Procrastinate; после пометки — заявка закрывается как `failed`.

### Guarantees / invariants (Гарантии системы)

- **Fail-closed:** без кандидата, прошедшего полную оценку, нет строки `publications` и нет доставки ([ADR-0003](#adr-0003)).
- **Слова цитат неизменны:** ни подготовка, ни редактор, ни финализация не меняют текст внутри сохранённой прямой цитаты. Цитату, которой нет в источнике, редактор убирает или заменяет точными словами источника.
- **Структурная правка атомарна:** пакет операций либо принят целиком после полной переоценки, либо откатан к точному предыдущему чекпойнту.
- **Сюжет не удаляется отбором:** отбор задаёт глубину; удалить можно только сюжет без единой опоры с текстом.
- **Превью безопасно:** `scripts/preview_article.py --run-id` повторяет прогон на замороженных данных, ничего не публикует и не создаёт страниц и обложек.

### Implementation References:

- **Telebrief:** `src/jobs/publication.py` (`generate_publication`), `src/publication/generation.py` (`_generate_article_with_run_retry`, Telegra.ph и обложка), `src/publication/event_editorial_adapter.py`, `src/publication/selection_ai.py`.
- **Telebrief:** `src/article_generator.py` (`ArticleGenerator._generate_from_event_article_context`), `src/publication/article_coverage.py`, `src/publication/article_material.py`, `src/publication/article_composition.py`, `src/publication/article_writer_input.py`, `src/publication/article_writer_context.py`, `src/publication/article_length.py`, `src/publication/story_threads.py`.
- **Telebrief:** `src/publication/article_finalization.py`, `src/publication/article_validator.py`, `src/publication/article_quality_policy.py`, `src/publication/article_editor.py`, `src/publication/article_kitchen.py`, `src/publication/article_trace.py`, `src/publication/errors.py`.
- **Telebrief:** `src/publication/delivery.py` (`_render_payload`), `src/publication/adapters.py`, `src/telegraph.py`, `src/image_generator.py`, `src/ai_providers.py` (`chat_completion_with_acceptance`).
- **Telebrief:** `src/publication/publication_window.py`, `src/publication/repository.py` (`resolve_run_publication_window`, `ensure_run_publication_window`), `src/publication/snapshot.py` (`_seal_on`).
- **Telebrief:** `src/publication/article_temporal_checks.py` (временные проверки и `ARTICLE_TEMPORAL_WRITER_RULES`), `src/publication/article_value_binding.py` (связь значения с источником), `src/publication/article_speaker.py` (алиасы, пол, число авторов), `src/publication/article_quote_masks.py` (маски и брань в цитатах), `src/publication/article_composition_checks.py`, `src/publication/article_evidence_checks.py`.
- **Telebrief:** `src/domain/edition_terminology.py` (термины издания), `src/publication/article_semantic_lexicon.py` (критические понятия).

[↑ Сценарий 3 (Уровень 2)](#l2-article)
