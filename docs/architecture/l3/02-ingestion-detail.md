---
id: "l3-ingestion-detail"
level: "L3"
eyebrow: "Уровень 3 · Компонент"
nav: "Сбор и обработка знаний"
group: "Знания"
---

## Сбор и обработка знаний

Процесс простыми словами — в [Сценарии 1](#l2-ingestion). Обоснования — [ADR-0001](#adr-0001), [ADR-0002](#adr-0002), [ADR-0004](#adr-0004).

::: tldr
**TL;DR для разработчика.** `scan_source` читает Telegram через Telethon и в одной транзакции пишет `source_items`/`source_item_revisions` и ставит `process_event_revisions`. Та делит ревизии на фрагменты, считает эмбеддинги вне транзакций и потоково кластеризует фрагменты в `stories` по косинусной близости к центроидам. Gate (`authority`) пачками до 10 сюжетов выносит три решения — scope, retention, enrichment — и пишет brief; Rich Analysis (`process_event_enrichment`) догоняет сюжеты с `enrichment=ANALYZE`. Все решения версионированы и привязаны к последнему фрагменту сюжета (`latest_assignment_id`).
:::

### Полная последовательность

```mermaid
sequenceDiagram
    participant Orch as 🧭 PublicationOrchestrator
    participant Scan as 📥 scan_source · collection
    participant TG as 💬 Telegram · Telethon
    participant Ing as 🧾 IngestionService
    participant Proc as 🧠 process_event_revisions · processing
    participant Emb as 🔢 Embedding provider
    participant Gate as 🚦 EventAuthorityService · authority
    participant Rich as 🔬 process_event_enrichment · processing
    participant LLM as ✨ OpenRouter
    participant DB as 🗄️ PostgreSQL
    Orch->>Scan: defer scan_source(source_id, PRE_PUBLISH, priority 100)
    Scan->>TG: окно lookback_hours без фильтра по id
    Scan->>TG: догрузка от водяного знака, до MAX_CATCHUP_PAGES страниц
    TG-->>Scan: CollectionBatch с outcome
    Scan->>Ing: persist batch
    Ing->>DB: source_items по UNIQUE(source_id, external_id)
    Ing->>DB: новая ревизия, если content_hash отличается от последней
    Ing->>DB: collection_runs, collection_checkpoints, publication_refresh_sources
    Ing->>Proc: defer process_event_revisions пачками по 50 в той же транзакции
    Proc->>DB: claim ревизий с lease и heartbeat
    Proc->>DB: source_fragments (FRAGMENTER_VERSION)
    Proc->>DB: кеш fragment_embedding_vectors по normalized_hash
    Proc->>Emb: embed_many для промахов кеша, вне транзакции
    Emb-->>Proc: векторы
    Proc->>DB: source_fragment_embeddings
    loop пачки по 20 фрагментов, своя транзакция
        Proc->>DB: кандидаты-сюжеты за active_window_hours, top max_cluster_candidates
        Proc->>DB: story_fragments и story_cluster_state или новый stories
    end
    Proc->>DB: mark_succeeded, сюжеты помечены dirty
    Gate->>DB: выбрать dirty сюжеты, собрать CHAT TIMELINE
    Gate->>LLM: Gate-пачка до triage_batch_size сюжетов
    opt ответ пустой или не читается как JSON
        Gate->>LLM: переспрос на том же слоте, до envelope_retries раз
    end
    opt ответ обрезан на лимите токенов (finish_reason=length)
        Gate->>LLM: без переспроса: каждый сюжет пачки отдельным вызовом
    end
    alt context_size или other
        Gate->>LLM: деление пачки пополам, одиночное восстановление
    end
    opt переспросы исчерпаны
        Gate->>DB: сюжеты отложены, вид degenerate_envelope, без исчерпания
    end
    LLM-->>Gate: scope, retention, enrichment, brief, same_incident
    Gate->>Gate: детерминированные guard-проверки
    Gate->>DB: story_event_triage_decisions, story_edition_scope_decisions, story_relations
    Rich->>DB: list_due_enrichment_assignments
    Rich->>LLM: Rich Analysis по фрагментам сюжета
    Rich->>DB: story_event_analysis_runs, story_revisions.event_payload
```

### Trigger (Триггер)

- **Сбор:** `scan_source(source_id, trigger)` в очереди `collection`. Перед выпуском — от `PublicationOrchestrator` с триггером `PRE_PUBLISH` и приоритетом `PRE_PUBLISH_PRIORITY = 100`. Плановый опрос `dispatch_due_sources` (интервал по умолчанию `DEFAULT_INTERVAL_MINUTES = 45` или `daily_times` источника) работает, когда `settings.periodic_ingestion_enabled: true`; в `config.yaml` сбор включён, интервал — `collection.telegram_interval_minutes = 45`.
- **Обработка:** `process_event_revisions(revision_ids)` ставит `IngestionService` в той же транзакции, что и ревизии, пачками по `revision_processing_batch_size = 50`. Страховка — `requeue_unfinished_revisions` каждые 10 минут: ревизии старше `RECOVERY_RETRY_AFTER_SECONDS = 600`, до `RECOVERY_MAX_REVISIONS_PER_SWEEP = 500` за проход. Берётся самый свежий хвост, но в очередь он ставится от старых к новым и вместе с незавершёнными родительскими сообщениями цепочек ответов — чтобы короткий ответ при кластеризации нашёл сюжет родителя.
- **Gate перед выпуском:** заявка, у которой есть сюжеты без актуального решения, ставит `process_publication_authority_gap(intent_id)` с приоритетом `PUBLICATION_AUTHORITY_PRIORITY = 100`; он раскладывает работу на `process_publication_authority_batch` в очереди `authority`.
- **Gate в фоне:** `periodic_background_authority_dispatch` (cron `0 */5 * * *`) → `dispatch_background_authority` → `process_background_authority_batch` с приоритетом `-10`. Требует `event_pipeline.background_authority_enabled: true`. Пауза между пачками задаётся `event_pipeline.triage_interval_seconds`. С 2026-12-13 она равна `0`: следующая пачка ставится сразу после пачки с прогрессом, без паузы ([ADR-0016](#adr-0016); прежняя пауза в час — [ADR-0012](#adr-0012)). Пачка по новой работе ставится через тот же замок `authority-background-queue`. Шард один (`authority_shard_count = 1`), вызовы идут по одному. Ожидающая пачка одна на шард: замок `authority-background-queue` не даёт открыть вторую цепочку. Повтор (`defer_background_authority_retry`) держит свой замок: пока он ждёт, цепочек может быть две.
- **Rich Analysis:** `periodic_event_enrichment_dispatch` каждые 5 минут ставит `process_event_enrichment(story_id, assignment_id)` для сюжетов с `retention = KEEP`, `enrichment = ANALYZE`, `scope_class ∈ {LOCAL, DIRECT_IMPACT}` и непросроченным повтором, не больше `rich_analysis_max_calls_per_cycle = 40` за цикл.

### Input (Входные данные и контракты)

- **Сессия Telegram:** личный аккаунт через Telethon, файл `sessions/user.session` в смонтированном томе. Создаётся интерактивно `python create_session.py`.
- **Окно чтения:** каждый скан берёт последние сообщения за `lookback_hours` (по умолчанию `DEFAULT_LOOKBACK_HOURS = 24`) без фильтра по id — только так видны правки старых сообщений. Если самое старое сообщение окна новее водяного знака, пропуск догружается назад не больше `MAX_CATCHUP_PAGES = 3` страниц; при упоре в лимит водяной знак сдвигается лишь до самого старого прочитанного id, и остаток читается в следующем скане.
- **Идентичность:** `source_items` уникальны по `(source_id, external_id)`, где `external_id` — id сообщения Telegram; тема форума — метаданные, не часть идентичности. Новая ревизия создаётся, только если хеш содержимого отличается от последней; гонку двух сборщиков закрывает `UNIQUE (source_item_id, revision_no)`.
- **Автор сообщения.** Telegram `sender_id` записывается в `source_items.author_external_id` (`sender_external_id` в `src/providers/telegram.py`); канал и анонимный отправитель без id. Для сообщений без id личность автора — отображаемое имя внутри одного источника; это слабее идентичности и описано в [рисках](#l3-risks).
- **Источники** — строки таблицы `sources`, синхронизируемые из `channels` в `config.yaml` (`src/ingestion/registry.py`). Коллекторы: `telegram` всегда, `facebook` только при `facebook.enabled: true`.

### Processing (что не видно на диаграмме)

- **Владение ревизиями.** `process_event_revisions` берёт ревизии с арендой `revision_claim_lease_seconds` и продлевает её фоновым heartbeat. Потеря аренды — `RevisionClaimLostError`, ревизии помечаются `failed` с типом ошибки из `classify_processing_failure` и подбираются recovery-проходом.
- **Транзакции.** Фрагменты пишутся в короткой транзакции; вызовы провайдера эмбеддингов идут вне любой транзакции пула (до `embedding_concurrency` пачек параллельно, сохранение строго по порядку); кластеризация — по 20 фрагментов (`_CLUSTER_CHUNK_SIZE`) в отдельной транзакции, до 3 повторов на кусок. Сбой куска не откатывает уже сохранённые эмбеддинги и предыдущие куски.
- **Объявление целиком.** Фрагментер сначала проверяет сообщение целиком (`classify_message_classified`): если это объявление о продаже или аренде — глагол предложения в начале плюс цена с валютой, телефон, «риелтор» или ссылка на вступление или бронирование, — все фрагменты сообщения получают причину отказа (`commercial_classified` или `private_classified`) и не становятся кандидатами. Гражданское сообщение сохраняет пофрагментную классификацию. Строки с 📍 сразу после абзаца с двоеточием остаются в этом абзаце (`is_pinned_address_line`), поэтому объявление об отключении сохраняет свои адреса. Версия — `FRAGMENTER_VERSION` (см. «Версии логики»).
- **Кеш эмбеддингов.** `fragment_embedding_vectors` уникальна по `(normalized_hash, model, dimensions)`: одинаковый текст в разных сообщениях отправляется провайдеру один раз. Текущая модель — `qwen/qwen3-embedding-8b:floor`, 1536 измерений, провайдер `openrouter` (секция `embedding` в `config.yaml`).
- **Кластеризация.** Векторы нормализуются (L2). Кандидаты — сюжеты издания с активностью за `active_window_hours = 72`, не больше `max_cluster_candidates = 20` (поиск по индексу кластеров в памяти воркера, запасной путь — запрос к БД). Присоединение при косинусной близости `≥ join_similarity = 0.84`, центроид пересчитывается инкрементально. «Тонкий» фрагмент (не больше `thin_fragment_max_content_words = 2` значимых слов) присоединяется только по ответу (`reply_join`, центроид не меняется), по почти дословному совпадению или к сюжету с соседним сообщением того же чата.
- **Gate-пачки.** До `triage_batch_size = 10` сюжетов (валидатор не пускает больше 10) и до `triage_max_input_chars = 48000` символов. При ошибках `context_size` и `other` пачка делится пополам (`_should_split_gate`, `_GATE_SPLIT_ERROR_KINDS`), не больше `triage_split_max_extra_calls_per_cycle = 8` дополнительных вызовов за цикл; сюжет, пропущенный в ответе, переотправляется один. Отклонённый проверкой сюжет тоже переотправляется один, и запрос называет причину отказа (`GATE_CORRECTION_NOTES`, `src/processing/event_triage.py`): без неё модель на том же входе часто повторяет ту же ошибку. Переключатель `triage_singleton_recovery_enabled` (по умолчанию `true`) при значении `false` отключает переотправку отклонённых сюжетов по одному: они сразу уходят в обычный повтор пачкой; пропущенные в ответе сюжеты переотправляются по-прежнему. Повтор ставится в очередь на `next_retry_at` (`defer_background_authority_retry`), поэтому не ждёт новой работы. Фоновая цепочка продолжается после пачки с прогрессом (`triaged > 0`), даже если часть сюжетов получила `invalid_response`: такой отказ не считается ошибкой провайдера. Ошибка провайдера (таймаут, лимит, сеть) и пачка без прогресса цепочку останавливают; её сюжеты ждут своего `next_retry_at`. Лог `event_first_gate_invalid_response` содержит `rejection_details` — коды проверок, которые перевели `PUBLISH`-свидетельства сюжета в `CONTEXT`, без текста. На одно назначение — `triage_max_attempts_per_assignment = 2` попытки, пауза `provider_retry_backoff_seconds = 300` с ростом до `3600`. Сбой аккаунта провайдера (`quota`: пустой баланс HTTP 402 или лимит запросов, `auth`: отклонённый ключ) попыткой не считается: сюжет не исчерпывается и ждёт с паузой до `3600` секунд, пока аккаунт снова не заработает (`ACCOUNT_LEVEL_ERROR_KINDS`, `src/processing/retry_policy.py`). Для `ProviderCascadeError` вид ошибки берётся из ошибок слотов (`dominant_kind`). Таймаут провайдера — `authority_provider_timeout_seconds = 540`. Вырожденный конверт — пустой `content` (`empty_completion`) или ответ, не читаемый как JSON, — переспрашивается на том же слоте не больше `envelope_retries = 2` раз, и только пока до конца этапа остаётся не меньше `envelope_retry_min_seconds = 45` секунд (`complete_json_envelope`, `src/processing/response_envelope.py`). Ответ, пришедший от модели из `EXCLUDED_ROUTED_MODELS` (фактическая модель роутера), отбрасывается как вид `excluded_model`, даже если читается как JSON или обрезан на лимите. Gate читает ответ потоком (`routed_model_rejection`, `_collect_routed_stream`, `src/ai_providers.py`): модель роутера видна в первом фрагменте, и при исключённой модели соединение закрывается сразу, без чтения всего ответа. Поток, который молчит дольше `ROUTED_FIRST_CHUNK_TIMEOUT_SECONDS = 20` секунд, закрывается так же. Он переспрашивается вне бюджета `envelope_retries`, до `MAX_EXCLUDED_MODEL_REASKS = 10` раз, пока хватает времени этапа; его обрыв пачку не делит ([ADR-0017](#adr-0017)). Ответ, обрезанный на лимите токенов (`finish_reason=length`, `token_budget`), не переспрашивается: тот же промпт воспроизводит тот же обрыв. Его сюжеты пачки получают `invalid_story_ids` с видом `truncated_envelope` и переотправляются по одному, как пропущенные в ответе; сюжет, который и поодиночке обрывается, откладывается как вид `degenerate_envelope` ([ADR-0016](#adr-0016)). Годный ответ с забракованными сюжетами не переспрашивается. Исчерпанный переспрос пустого или нечитаемого ответа даёт вид `degenerate_envelope`: сюжеты пачки отложены без проверки, `invalid_story_ids` пуст, поэтому деления и поштучного восстановления нет. Вид не исчерпывает сюжет и не останавливает фоновую цепочку: повтор идёт с паузой `provider_retry_backoff_seconds`, исчерпание наступает после `degenerate_max_attempts = 6` циклов подряд ([ADR-0015](#adr-0015)). Каждый вызов с вырожденным ответом пишет строку в `story_event_triage_runs` со `error_kind = degenerate_envelope` и `routed_model`; администраторам уходит алерт с ключом `degenerate-envelope:<модель>`. Выбор исключённой модели алерта не даёт. Если сюжет исчерпал `degenerate_max_attempts` циклов, уходит алерт `gate-envelope-exhausted`.
- **Уведомления о фоновой модели.** О таймауте или ошибке сервера слота с `processing` в имени администраторы узнают после `BACKGROUND_ALERT_AFTER_FAILURES = 3` неудач подряд в одном процессе. Успешный ответ обнуляет счёт. Остальные виды сбоев и слоты публикаций уведомляют сразу. Если слот один, уведомление не говорит о паузе: пауза для него не действует.
- **Кеш решений Gate.** Фоновый Gate не вызывает модель для сюжета, у которого уже есть решение для текущего назначения (`_lookup_cached_decisions`). Если такого решения нет, а предыдущее решение сюжета — `DROP`, и каждый фрагмент, пришедший после него, повторяет фрагмент, который в сюжете уже был, решение переносится на новое назначение без вызова модели (`_lookup_repeat_decisions`). Повтором считается фрагмент длиной от `GATE_REPEAT_REUSE_MIN_WORDS = 6` слов, у которого совпадают текст фрагмента, всё исходное сообщение и родитель ответа; регистр и пробелы не учитываются. Перенесённые строки записываются в обе таблицы решений с `run_id` вызова, который вынес решение, поэтому заявка видит назначение обработанным. Так не проверяются заново объявления, которые публикуют снова и снова. Короткая реплика («Свет дали»), предложение внутри другого сообщения (например, заключительная фраза нового объявления водоканала) и сюжет с прежним `KEEP` проверяются моделью. Gate перед выпуском (`source_cutoff_at`) кешем не пользуется.
- **Хронология чата.** Gate получает `CHAT TIMELINE` — не цитируемый контекст. Свидетельство, которое берёт место, число или цитату только из строки хронологии, получает `publication_use = CONTEXT`; выжимка с такой деталью уходит в ограниченное восстановление (`context_detail_in_summary`).
- **Формулировки Gate.** Промпт (`GATE_ORDINAL_AND_HEDGE_RULES`, `src/processing/gate_fidelity_rules.py`) требует, чтобы порядковый срок оставался порядковым («4 неделю» → «идёт четвёртая неделя», не «четыре недели») и чтобы оговорки и пересказ с чужих слов («похоже», «кажется», «по словам соседей») оставались в факте и заголовке. Правило работает только в промпте: ни дополнительного вызова модели, ни детерминированного шлюза.
- **Время по часам жителей.** Gate и анализ получают время сообщений и хронологии чата по `stable_context.resident_clock` из профиля города (`to_resident_time`). Модель переносит это время в факты, поэтому UTC давал бы в тексте неверный час. Без настройки остаётся UTC.
- **Место из контекста.** `clear_context_only_service_locations` (`src/processing/conversation.py`) очищает `service_state.location`, если его называет только строка `CHAT TIMELINE` или родительское сообщение ответа. Свидетельство остаётся `PUBLISH`, без этого места. Проверка идёт до проверки заголовка.
- **Дата из родительского сообщения.** Дату, время или длительность, которые называет только родительское сообщение, ответ не наследует (`src/processing/reply_parent_values.py`). Gate переводит такое свидетельство в `CONTEXT`. Если публиковать больше нечего или значение попало в заголовок, Gate спрашивает модель повторно. Rich Analysis в этом случае отбрасывает свой ответ, и остаётся краткая карточка Gate. Номера домов и маршрутов не проверяются. Прямой ответ «да» или «нет» тоже не проверяется.
- **Фамилия вместо улицы.** «Там вон плотникова прорывается, не буду занимать линию» говорит об участнице чата, а не о прорыве трубы. Ответ отклоняется (`surname_read_as_street`, `src/processing/street_reading.py`), если модель назвала имя улицей и верны три условия: в источнике рядом нет признака места, профиль города не знает такой улицы, а у участника того же чата за 30 дней есть такая фамилия. Gate спрашивает модель повторно, Rich Analysis оставляет карточку Gate.
- **Сводки о бомбардировщиках.** Репост о взлётах Ту-160 или пусковых рубежах получает `OUT_OF_SCOPE` (`src/processing/air_monitoring.py`). Проверка читает всё исходное сообщение, потому что отдельный абзац уже не говорит, о каких бортах речь. Сюжет остаётся, если сообщение называет город или населённый пункт района, если автор пишет «у нас» или если в сюжете есть другое сообщение.
- **Детерминированные guard-проверки после ответа модели:** `broad_region_without_focus_impact` (общие областные новости без упоминания мест издания → `OUT_OF_SCOPE/DROP`), `story_placed_outside_by_message` (абзац после внешнего места без местного маркера → `OUT_OF_SCOPE`), `unsupported_fire_reading` («горят окна» — это свет, а не пожар). До них `restore_payload_source_wording` (`src/processing/source_wording.py`) возвращает формулировку источника: убирает «на улице», если источник так называет другой объект («водовода Самотёк»), убирает «аварийных» у работ без признаков аварии и исправляет «перевязку» на «переврезку». Места в обеих проверках ищет `_contains_any_anchor` (`src/processing/edition_scope.py`) в любом падеже, по-русски и по-украински: «під Бердянськом» — это город, а не прилагательное улицы, многословное место узнаётся по основе каждого слова плюс окончание до трёх букв («Бердянського району»), а пояснение в скобках у якоря («Осипенко (село Бердянского района)») при поиске не учитывается. Прилагательное от города («Севастопольская») по-прежнему не считается самим городом.
- **Услуга в тексте источника.** `service_state` свидетельства должен опираться на слово его услуги в тексте источника (`detect_service_families`, `src/domain/service_taxonomy.py`), иначе свидетельство становится `CONTEXT`. Свет узнаётся и по признакам: «генератор», «стабилизатор», «фаза», показание сети («пришла 218»), а также «потух»/«погасло» и «мигнул»/«моргает», если реплика не называет другую услугу («Юпитер погас» — интернет). Отопление узнаётся по батареям рядом со словом о температуре («батареи холодные», «не греют»): «батарейки» и «солнечная батарея» — это хранение энергии. Показание сети засчитывается, только если после числа нет слова («пришла 218», «190 в»), поэтому «пришли 200 человек» и «150 в месяц» светом не считаются. Транспорт узнаётся по «проехало» и «ездят». Словарь знает украинские основы для сообщений украиноязычных каналов: «світло», «електро», «опалення», «проїзд», «рух», «вибух», «обстріл». Без этих слов модель правильно читала реплику, а проверка переводила единственное свидетельство в `CONTEXT`. Gate отклонял сюжет как `unsupported_publish_extraction`, и после двух одинаковых попыток сюжет исчерпывался. Провайдер узнаётся по однословному имени или псевдониму из `operational_context.connectivity` профилей городов (`profile_telecom_provider_names`).
- **Rich Analysis** запускается не раньше чем через `analysis_quiet_seconds = 120` после последнего фрагмента и не чаще чем раз в `analysis_min_interval_seconds = 600` на сюжет; до `analysis_max_attempts_per_assignment = 2` попыток.

### Output (Выходные данные и изменение состояния)

- **Решение Gate** (`story_event_triage_decisions`): `retention ∈ {KEEP, DROP}`, `enrichment ∈ {NONE, BRIEF, ANALYZE}` с ограничением `(DROP, NONE)` или `(KEEP, BRIEF|ANALYZE)`, `brief_payload`, `triage_version`, `scope_config_hash`.
- **Решение о географии** (`story_edition_scope_decisions`): `scope_class ∈ {LOCAL, DIRECT_IMPACT, OUT_OF_SCOPE, UNCERTAIN}`, `scope_version`, `scope_config_hash`.
- **Связи** `story_relations` типа `same_incident` — навигация для редакции; сюжеты, факты и источники они не сливают.
- **Разбор** — `story_revisions.event_payload` (`EventPayload`): свидетельства с `kind` (`established_fact`, `community_report`, `resident_question`, `service_access`, `official_statement`, `commercial_offer`), `publication_use` (`PUBLISH`, `CONTEXT`, `EXCLUDE`), id исходных фрагментов и, для `service_access`, вложенным `service_state`.

```mermaid
erDiagram
    sources ||--o{ source_items : "содержит"
    source_items ||--o{ source_item_revisions : "версии"
    source_item_revisions ||--o{ source_fragments : "делится на"
    source_fragments ||--|| source_fragment_embeddings : "отпечаток"
    fragment_embedding_vectors ||--o{ source_fragment_embeddings : "кеш вектора"
    source_fragments ||--o| story_fragments : "входит в"
    stories ||--o{ story_fragments : "собирает"
    stories ||--|| story_cluster_state : "центроид"
    stories ||--o{ story_revisions : "версии разбора"
    stories ||--o{ story_event_triage_decisions : "решения Gate"
    stories ||--o{ story_edition_scope_decisions : "география"
    editions ||--o{ stories : "владеет"
```

### Constraints (Ограничения: лимиты, повторы)

<div class="tw">

| Что | Значение | Где задаётся |
| --- | --- | --- |
| Максимальная длина фрагмента | 1200 символов | `event_pipeline.fragment_max_chars` |
| Пачка эмбеддингов | 128 | `event_pipeline.embedding_batch_size` |
| Окно кластеризации | 72 ч | `event_pipeline.active_window_hours` |
| Порог присоединения | 0.84 | `event_pipeline.join_similarity` |
| Повторы `process_event_revisions` | 2 попытки, 30 с + 60 с линейно | `EVENT_REVISION_PROCESSING_RETRY_STRATEGY` |
| Параллельность `processing` | не больше 2 | `MAX_SAFE_PROCESSING_CONCURRENCY` |
| Параллельность `authority` | не больше 4 | `MAX_SAFE_AUTHORITY_CONCURRENCY` |
| Шарды фонового Gate | 1 | `event_pipeline.authority_shard_count` |
| Пауза фонового Gate | `0` — без паузы (с 2026-12-13; раньше 3600 с, [ADR-0012](#adr-0012)) | `event_pipeline.triage_interval_seconds` |
| Ответ Gate | до 12 288 токенов; ответ на 10 сюжетов без reasoning укладывается примерно в 4 тыс. Предел ограничивает цену зациклившегося ответа: обрезанный ответ не разбирается, и сюжеты пачки переотправляются по одному ([ADR-0016](#adr-0016)) | `event_pipeline.triage_max_output_tokens` |

</div>

### Failure scenarios (Сценарии ошибок и обработка сбоев)

<div class="tw">

| Исход сбора | Что происходит | Влияние на выпуск |
| --- | --- | --- |
| `success` | Батч сохранён | Источник `succeeded` |
| `transient` | Частичный батч сохраняется, `TransientCollectionError` запускает повтор Procrastinate (безопасно: сбор идемпотентен) | Заявка ждёт, оркестратор переставляет скан |
| `rate_limited` | Сохраняется `backoff_until` из retry-after Telegram, задача завершается | Если пауза выходит за дедлайн — заявка `failed` с `rate_limit_deadline` |
| `auth_required`, `account_action_required`, `access_denied`, `source_not_found`, `layout_changed`, `permanent` | Исход записывается, автоматического повтора нет | Заявка `failed` с `error_kind = source_<исход>` |

</div>

- Сбой обработки ревизии — ревизии `failed`, повтор через recovery-проход.
- Сбой Gate или Rich Analysis — повтор с паузой. После исчерпания попыток сюжет остаётся без актуального решения и не попадает в снимок выпуска ([ADR-0004](#adr-0004)). Сбой аккаунта провайдера попытки не тратит, поэтому пустой баланс задерживает сюжеты, но не исключает их.

### Guarantees / invariants (Гарантии системы)

- **Фрагмент — ровно в одном сюжете:** `UNIQUE (fragment_id)` в `story_fragments`.
- **Ни одна ревизия не теряется для обработки:** постановка задачи в транзакции сбора и recovery-проход.
- **Решение Gate однозначно для состояния сюжета:** `UNIQUE (story_id, latest_assignment_id, triage_version, scope_config_hash)`; для географии — `UNIQUE (story_id, latest_assignment_id, scope_version, scope_config_hash)`. Новый фрагмент меняет `latest_assignment_id`, и сюжет требует нового решения; исключение — перенос `DROP` при дословном повторе («Кеш решений Gate»).
- **Сетевые вызовы не держат соединения пула:** эмбеддинги и LLM вызываются вне транзакций.
- **Вопрос жителя не создаёт состояние службы:** `normalize_question_evidence` переводит `resident_question` в `CONTEXT`.

### Версии логики

`FRAGMENTER_VERSION = "v3"`, `TRIAGE_VERSION = "v20"`, `SCOPE_VERSION = "v1"`, `ANALYSIS_VERSION = "v10"`. Версия Gate `v20` вводит правила из «Формулировок Gate» и очистку места из контекста; при выкладке активное окно 72 ч переобрабатывается, это платные вызовы ([Риски](#l3-risks)). Смена версии не переписывает сохранённые решения: выпуск будет читать старые, пока сюжеты активного окна не переобработаны. Сравнение «до/после» на старых данных проверяет только композицию, а не новую логику.

### Implementation References:

- **Telebrief:** `src/jobs/ingestion.py` (`scan_source`, `dispatch_due_sources`), `src/ingestion/service.py`, `src/ingestion/repository.py`, `src/ingestion/registry.py`, `src/ingestion/schedule.py`.
- **Telebrief:** `src/providers/telegram.py` (`TelegramCollector`), `src/providers/facebook/` (выключен).
- **Telebrief:** `src/jobs/event_processing.py`, `src/processing/fragments.py`, `src/processing/embeddings.py`, `src/embedding_providers.py`, `src/processing/event_clustering.py`, `src/processing/cluster_index.py`, `src/processing/conversation.py`.
- **Telebrief:** `src/jobs/event_authority.py`, `src/processing/event_authority.py`, `src/processing/event_triage.py`, `src/processing/edition_scope.py`, `src/processing/fire_reading.py`, `src/jobs/event_enrichment.py`, `src/processing/event_analysis.py`, `src/domain/event_payload.py`.
- **Telebrief:** миграции `migrations/0004_source_items.sql`, `0021_event_first_pipeline.sql`, `0022_event_edition_scope.sql`, `0023_event_gate_enrichment.sql`.

[↑ Сценарий 1 (Уровень 2)](#l2-ingestion)
