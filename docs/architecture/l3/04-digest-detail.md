---
id: "l3-digest-detail"
level: "L3"
eyebrow: "Уровень 3 · Компонент"
nav: "Дайджест: генерация и проверка"
group: "Выпуск"
---

## Дайджест: отбор, генерация, проверка, доставка

Процесс простыми словами — в [Сценарии 2](#l2-digest). Почему без запасного текста — [ADR-0003](#adr-0003). Редакционные правила продукта — `AGENTS.md` §0.2 и §0.10 в корне репозитория.

::: tldr
**TL;DR для разработчика.** Цепочка задач очереди `publication`: `select_stories_for_publication` → `generate_publication` → `prepare_delivery_payloads` → `deliver_publication_payload`. Отбор — `FailOpenSelectionModel` (модель, при сбое — эвристика). Генерация (`publication_type = digest_grouped`, `digest_narrative_mode: single_call`): детерминированный `DigestPresentationPlan` и композиция по рубрикам → один вызов автора → `assess_digest_candidate` → до 3 вызовов `DigestEditor` с сохранением последней точно проверенной версии. Детерминированного запасного рендера нет: без принятого кандидата — `PublicationGenerationError`.
:::

### Полная последовательность

```mermaid
sequenceDiagram
    participant Prep as 🧭 prepare_publication_from_intent
    participant Sel as 🎯 select_stories_for_publication
    participant Gen as 📰 generate_publication
    participant LLM as ✨ OpenRouter
    participant Del as 📤 delivery-задачи
    participant Bot as 📢 Telegram Bot API
    participant DB as 🗄️ PostgreSQL
    Prep->>DB: publication_runs, seal_candidates в publication_candidates
    Prep->>Sel: defer в той же транзакции
    Sel->>DB: кандидаты, жёсткие исключения HARD_EXCLUSION_REASONS
    Note over Sel,DB: нет кандидатов: run failed, error_kind no_candidates, генерация не ставится
    Sel->>LLM: AIPublicationSelectionModel INCLUDE или OMIT с presentation_intent
    alt сбой модели или ноль INCLUDE на непустом наборе
        Sel->>Sel: HeuristicSelectionModel
    end
    Sel->>DB: publication_selection_decisions, publication_inputs (selected_inputs_sealed)
    Sel->>Gen: defer generate_publication
    Gen->>DB: FrozenEditorialInput, status=generating
    Gen->>Gen: build_digest_presentation_plan и фильтр частной болтовни
    Gen->>Gen: build_digest_composition: рубрики и тематические пучки
    Gen->>DB: память ситуаций edition_situation_memory_snapshots
    Gen->>LLM: generate_narrative_draft, таймаут 600 с
    LLM-->>Gen: DigestNarrativeDraft
    Gen->>Gen: sanitize и assess_digest_candidate
    loop до 3 вызовов, пока есть блокирующие находки
        Gen->>LLM: DigestEditor с находками и разрешённым scope
        LLM-->>Gen: правки
        Gen->>Gen: полная переоценка точного кандидата
    end
    alt принятый кандидат есть
        Gen->>DB: publications с digest_presentation_plan и digest_coverage_trace
        Gen->>Del: defer prepare_delivery_payloads
        Del->>DB: неизменяемый payload telegram_channel
        Del->>Bot: sendMessage одним постом
        Del->>DB: publication_delivery_attempts, status succeeded
    else кандидата нет
        Gen->>DB: publication_runs failed, publication_generation_attempts
        Gen->>Gen: retry_digest_publication через 20 минут или уведомление
    end
```

### Trigger (Тригер)

`prepare_publication_from_intent` после того как заявка стала `preparing` ([Заявка на выпуск](#l3-readiness-detail)). Каждая следующая задача ставится предыдущей в её транзакции.

### Input (Входные данные и контракты)

- **Кандидаты** — сюжеты издания со снимком на `knowledge_snapshot_at`, текущей ревизией, решением Gate `KEEP` и `scope_class ∈ {LOCAL, DIRECT_IMPACT}`; сюжеты без актуального решения исключаются.
- **Рубрики** — `settings.digest_rubrics.items` в `config.yaml` (`focus`, `infrastructure`, `safety`, `mobility`, `communications`, `health`, `civic_services`, `education_culture`, `society`, `environment`, `economy`, `other`) с `min_similarity: 0.38` для отнесения сюжета к рубрике.
- **Материал автора** — карточки сюжетов с фактами `PUBLISH`, цитируемым текстом и id опор. Текст родительского сообщения в ответе (`in_reply_to`) не цитируется; время наблюдения не показывается как дата события. Исключение: время живых сообщений об опасности (ниже).
- **Модели** — слоты `OPENROUTER_MODEL` из `.env` по `AGENTS.md` §13.1; модель, не объявленная в `.env`, отклоняется `validate_model_allowed` до сетевого запроса.

### Processing (что не видно на диаграмме)

- **Отбор не проверяет факты.** `FailOpenSelectionModel` переходит на эвристику при исключении или если модель вернула ноль `INCLUDE` для непустого набора (кроме валидного случая «всё — реклама»).
- **Приоритет рубрик** при бюджете поста — `_PRIORITY_RUBRIC_WEIGHTS`: `focus` 110, `infrastructure` 100, `safety` 90, `civic_services` 80, `mobility` 75, `communications` 70, `health` 65 и ниже.
- **Рубрика по теме сюжета.** Слово об атаке или взрыве в сводке переводит сюжет в `safety`. Исключение: тема сюжета транспортная и сама не называет происшествие («автобусы заменили: улица закрыта после ночной атаки»). Такой сюжет остаётся в `mobility` (`transport_topic` в `src/publication/rubrics.py`). Название улицы не считается упоминанием услуги: «на улице Транспортной нет света» — это свет, а не транспорт. `mask_street_names` (`src/domain/service_taxonomy.py`) заменяет имя с заглавной буквы рядом со словом «улица», «переулок», «проспект» и т. п. до поиска семейств услуг (`detect_service_families`).
- **Допуск сюжета.** `validate_story_publication_eligibility` (`src/publication/story_quality.py`) требует, чтобы текст называл событие. Правило общее для дайджеста и статьи. Событие распознаётся по закрытому списку слов или как состояние услуги: услуга, её состояние и место в одном предложении (`is_located_service_state` в `src/publication/service_state_report.py`). Название города местом не считается. Сюжет без события получает причину `lacks_meaningful_predicate`.
- **Частная болтовня.** `is_unlocated_service_remark` исключает из плана реплику одного автора без места, где каждое слово из словаря статусов: жалобу, рассказ о своём договоре, работы без адреса или срок без названия услуги. Город издания считается местом, только если его назвал сам автор. Место из сообщения, на которое автор отвечал, не учитывается. Несколько источников, официальное заявление или место в наблюдении сохраняют сюжет.
- **Список телефонов.** `is_phone_list_notice` исключает пост жителя, который состоит только из номеров: сами номера дайджест не печатает.
- **Вопрос без ответа.** `is_question_only_report` исключает сюжет, все факты которого лишь пересказывают вопрос жителя. Ответ или собственное сообщение автора сохраняют сюжет.
- **Частный поиск жилья.** `is_private_housing_search` исключает сюжет, все факты которого говорят только о том, что одна семья ищет, снимает или покупает жильё. Контакты дайджест не печатает, поэтому помочь читатель не сможет. Поиск жилья после пожара или обстрела и объявления администрации остаются.
- **Уцелевший дом без места.** `is_unlocated_intact_home` исключает реплику «мой дом цел», если ни факт, ни источник не называют места из профиля города. Слово «завод» без названия местом не считается.
- **Время живых сообщений об опасности.** `annotate_message_times` (`src/publication/digest_message_time.py`) добавляет к факту о выстрелах, взрыве или летящих дронах время отправки: «сообщение отправлено около 04:05». Время берётся по часам жителей (`stable_context.resident_clock` в профиле города), а не по часовому поясу издания. Если сообщение отправлено не в день выпуска, добавляется дата. На сюжет приходится одно время, самое раннее. Рассказ о прошлом, о последствиях или сообщение длиннее 160 знаков времени не получает. Без `resident_clock` в профиле шаг ничего не меняет.
- **Эпизоды.** Сюжеты, связанные Gate как `same_incident`, образуют эпизод (`digest_episodes.py`): карточка из рубрики `other` наследует рубрику эпизода, а карточка конкретной рубрики не переезжает.
- **Бюджет длины.** Композиция целится в 2500–3700 знаков (`target_budget ≤ 3900`), проверка — 4096 видимых символов и 4096 единиц UTF-16. Оценка стоимости факта умножается на `_SYNTHESIS_COST_PERCENT` = 65%: писатель сводит связанные факты в общие пункты, и в прогонах 385–398 текст занимал 48–58% оценки, так что без поправки половина поста пустовала, а большая часть сюжетов откладывалась. При равном приоритете первым допускается пакет с самым свежим источником (`source_publication_time` или `observed_time`), чтобы дайджест отражал состояние на момент отсечки. Если кандидат безопасен и полон, но длинный, третий вызов редактора перекомпоновывает разрешённые темы; обрезка запрещена.
- **Факты без района.** Улица, которую профиль не относит ни к одному району, получает район `unknown:<fact_id>`. Такие факты одной рубрики, одной услуги и одного известного состояния `build_digest_composition` собирает в общие единицы композиции, до `_UNRESOLVED_UNIT_MAX_FACTS` = 3 фактов в каждой. Сюжет целиком попадает в одну единицу, сильные и свежие сюжеты идут первыми. Сюжет с фактами в нескольких таких группах остаётся по одному факту на единицу: иначе группы склеились бы в один пакет допуска «всё или ничего». Связь между фактами единицы остаётся `RELATED_ONLY`, общая услуга не доказывает один инцидент.
- **Приоритет фактов.** Стрельба, прилёт, пострадавшие и раненые относятся к безопасности наравне со взрывом и пожаром (`_CORE_SAFETY_FACT_PREFIXES`). `_priority` считает розыск пропавшего человека сведениями о безопасности, если в тексте нет слов услуги («пропал свет» к розыску не относится). Личная просьба о помощи («просит помочь») без услуги и без признаков безопасности получает не больше `_PERSONAL_REQUEST_PRIORITY_CAP` = 47. Это понижение, а не исключение: при запасе бюджета просьба остаётся в дайджесте.
- **Чекпойнты.** Каждая версия, прошедшая полную оценку, сохраняется как «последний точно проверенный кандидат». Неудачная правка не портит его, а находки отвергнутой правки передаются следующему вызову.

### Validation (Валидация)

`assess_digest_candidate` проверяет точный отрендеренный пост. Примеры кодов находок:

<div class="tw">

| Группа | Коды |
| --- | --- |
| Опора на источник | `UNSUPPORTED_DIGEST_RELATION`, `VISIBLE_PROSE_FACT_BINDING`, `VISIBLE_PLACE_FACT_BINDING`, `UNBOUND_LOCATOR_TRANSFER`, `NON_PLACE_NAME_AS_PLACE`, `QUESTION_AS_META_NEWS` |
| Язык текста | `UNEXPECTED_SCRIPT_IN_TEXT` |
| Полнота | `SELECTED_STORY_COVERAGE`, `MATERIAL_FACT_COVERAGE`, `DIGEST_DUPLICATE_REQUIRED_FACT_ID` |
| Кухня сбора и мусор | `SOURCE_META_NARRATION`, `SOURCE_PROCESS_DESCRIPTION`, `CHAT_SLANG_OR_METADATA`, `CLASSIFIED_AD_LEAK`, `DIRECTORY_PAYLOAD_DOMINANCE`, `RAW_TECHNICAL_TOKEN` |
| Размер и форма поста | `TELEGRAM_SINGLE_POST_LIMIT`, `TELEGRAM_ENTITY_OFFSETS` |
| Предупреждения для редактора (сами по себе не блокируют) | `DIGEST_OVER_BUDGET`, `OVERLONG_SYNTHESIS`, `FRAGMENTED_SERVICE_REPORTS`, `REPETITIVE_GENERIC_HEADLINES`, `DUPLICATED_ATTRIBUTION`, `REPEATED_SUPPORTED_MEASUREMENT`, `REPEATED_SCHEDULE`, `MESSAGE_TIME_MISSING`, `DUPLICATE_LEADING_EMOJI` |

</div>

До проверки `sanitize_digest_narrative_draft` без вызова модели убирает следы переписки вне прямых цитат: «участник обсуждения» становится «жителем» в той же форме, «жители в обсуждении пишут» — «жители пишут». Заголовок удаляется, если тело начинается с него же или состоит из одной фразы, которая ничего к нему не добавляет. Указание на источник при этом сохраняется. Остальное (`SOURCE_META_NARRATION`, один график дважды в пункте, отсутствие одной услуги в двух коротких пунктах, когда о нём уже сказано по всему городу) передаётся редактору и само по себе не блокирует выпуск.

Связка, которую нельзя проверить детерминированно, помечается `NOT_EVALUATED`, а не «проверено».

Число или время сверяется с фактом о том же месте. Если этот факт значения не содержит, проверка ищет его в фактах пункта, у которых место не распознано (ответ «не было уже 10 дней» на вопрос об улице). Найденное значение получает `RISK_FIELD_FACT_BINDING` и не блокирует выпуск. Значение, которого нет ни в одном таком факте или которое принадлежит факту о другом месте, блокируется как `UNSUPPORTED_CONCRETE_CLAIM`.

### Output (Выходные данные и изменение состояния)

- `publications`: заголовок, пустой лид (`lead = ""` для группового дайджеста), тело; `metadata.digest_presentation_plan` (обязателен для аудита), `metadata.digest_coverage_trace`, `digest_quality_audit`, версии промптов (`digest-editorializer-v22-item-cohesion`, `digest-editor-v4-item-cohesion`).
- `publication_generation_attempts`: каждая попытка автора и редактора со статусом и `error_kind` (`digest_narrative_timeout`, `digest_narrative_synthesis_failed` и другие).
- `publication_delivery_payloads` — неизменяемый payload на платформу; `publication_delivery_attempts` — каждая попытка отправки.

### Constraints (Ограничения: таймауты, лимиты, повторы)

<div class="tw">

| Что | Значение | Где задаётся |
| --- | --- | --- |
| Таймаут автора | 600 с | `publication_editorial.digest_narrative_timeout_seconds` |
| Ожидание одной модели в дайджесте | 180 с, потом следующий слот | `DIGEST_SLOT_TIMEOUT_SECONDS` |
| Ответ автора | до 2800 токенов | `publication_editorial.digest_narrative_max_output_tokens` |
| Ответ отбора | до 8192 токенов | `publication_editorial.selection_max_output_tokens` |
| Вызовы редактора | до 3 | `_repair_digest_candidate` |
| Повторы задач `publication` | 3 попытки, 30 с + 60 с линейно | `PUBLICATION_RETRY_STRATEGY` |
| Повторы планового дайджеста | до 3 попыток, через 1200 с, не позже чем за 600 с до `deadline_at` | `DIGEST_RETRY_MAX_ATTEMPTS`, `DIGEST_RETRY_DELAY_SECONDS`, `DIGEST_RETRY_MIN_LEAD_SECONDS` |
| Запасной рендер | выключен | `digest_allow_deterministic_fallback: false` |
| Статистика | выключена | `include_statistics: false` |

</div>

### Failure scenarios (Сценарии ошибок и обработка сбоев)

- **Автор упал или вышел по таймауту** — попытка `failed`; при выключенном запасном рендере — `PublicationGenerationError`.
- **Нет принятого кандидата после редактора** — `PublicationGenerationError("DIGEST_AI_NARRATIVE_REQUIRED…")`; нарушение инварианта покрытия — `DigestCoverageInvariantError`.
- **Плановый дайджест** — `_schedule_digest_retry` ставит `retry_digest_publication` с новым ключом `retry-N:`; уведомление владельцу отправляется, только если повтор не поставлен. Ручной запуск не повторяется.
- **Таймаут отправки в Telegram** — доставка получает статус `outcome_unknown`. Bot API не позволяет узнать, создан ли пост, поэтому `reconcile_outcome` возвращает `unknown`, и повторная отправка не выполняется: нужна ручная проверка канала.
- **Провайдер недоступен до пометки run как `failed`** — задача повторяется Procrastinate, заявка остаётся открытой.

### Guarantees / invariants (Гарантии системы)

- **Только проверенный текст:** публикуется последний кандидат с полной успешной оценкой; рендер не меняет его формулировки.
- **100% покрытие:** каждый сюжет `DigestPresentationPlan` и каждый обязательный факт представлены в тексте (`SELECTED_STORY_COVERAGE`, `MATERIAL_FACT_COVERAGE`, `DigestCoverageInvariantError`).
- **Нет дублей поста:** неизменяемый payload и запрет повторной отправки при неизвестном исходе.
- **Воспроизводимость:** вход генерации — запечатанные `publication_inputs` на снимке; превью (`scripts/preview_digest.py`) проходит тот же путь без доставки.

### Расхождения с `AGENTS.md`

`AGENTS.md` §5.1 и §5.3 описывают панель City Situation и откат на детерминированный черновик. В коде откат выключен, а при наличии тематических пучков автор не получает план City Situation (`situation_plan=None` в `generation.py`). Этот документ описывает поведение кода; приоритет имеет §0.2 ([Риски](#l3-risks)).

### Implementation References:

- **Telebrief:** `src/jobs/publication.py` (задачи, `_schedule_digest_retry`, `retry_digest_publication`), `src/publication/selection.py`, `src/publication/selection_ai.py` (`FailOpenSelectionModel`).
- **Telebrief:** `src/publication/generation.py` (`PublicationGenerationService`, `_repair_digest_candidate`), `src/publication/digest_presentation.py`, `src/publication/digest_composition.py`, `src/publication/digest_episodes.py`, `src/publication/digest_status_chatter.py`, `src/publication/digest_message_time.py`, `src/domain/resident_clock.py`, `src/publication/situation_memory.py`.
- **Telebrief:** `src/publication/digest_narrative.py`, `src/publication/digest_editor.py`, `src/publication/digest_assessment.py`, `src/publication/digest_coverage.py`, `src/publication/digest_quality_diagnostics.py`, `src/publication/digest_relation_support.py`, `src/publication/renderers.py`.
- **Telebrief:** `src/publication/delivery.py`, `src/publication/adapters.py` (`TelegramChannelDestinationClient`), `src/ai_providers.py` (`validate_model_allowed`), `src/config/schemas/publication.py`.

[↑ Сценарий 2 (Уровень 2)](#l2-digest)
