"""
Сервис для работы с ProxyAPI (OpenAI-совместимый API)
https://proxyapi.ru/docs/openai-text-generation
"""
import base64
import json
import re
import time
import logging
from typing import Optional

from openai import OpenAI, BadRequestError

from backend.config import settings
from backend.models.schemas import CompetitorAnalysis, ImageAnalysis

# Логгер для сервиса
logger = logging.getLogger("competitor_monitor.openai")

# Reasoning-модели (o-серия, всё семейство gpt-5) принимают только
# max_completion_tokens и отвергают max_tokens с 400 unsupported_parameter.
# Граница (?:^|/) — чтобы ловить и префиксы агрегаторов вида openai/gpt-5.5
REASONING_MODEL_RE = re.compile(r"(?:^|/)(?:o[134]|gpt-5)")


class OpenAIService:
    """Сервис для анализа через ProxyAPI"""
    
    def __init__(self):
        logger.info("=" * 50)
        logger.info("Инициализация OpenAI сервиса")
        logger.info(f"  Base URL: {settings.openai_base_url}")
        logger.info(f"  Модель текста: {settings.openai_model}")
        logger.info(f"  Модель vision: {settings.openai_vision_model}")
        logger.info(f"  API ключ: {'*' * 10}...{settings.openai_api_key[-4:] if settings.openai_api_key else 'НЕ ЗАДАН'}")
        
        # ProxyAPI - OpenAI-совместимый API для России
        self.client = OpenAI(
api_key=settings.openai_api_key,
base_url=settings.openai_base_url
        )
        self.model = settings.openai_model
        self.vision_model = settings.openai_vision_model
        # Кэш решений адаптации параметров: (параметр, модель) -> значение,
        # чтобы 400-я ошибка поколения модели обрабатывалась один раз за процесс
        self._param_adaptation = {}
        
        logger.info("OpenAI сервис инициализирован успешно ✓")
        logger.info("=" * 50)
    
    def _parse_json_response(self, content: str) -> dict:
        """Извлечь JSON из ответа модели"""
        logger.debug(f"Парсинг JSON ответа, длина: {len(content)} символов")
        
        # Пробуем найти JSON в markdown блоке
        json_match = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', content)
        if json_match:
            content = json_match.group(1)
            logger.debug("JSON найден в markdown блоке")
        
        # Пробуем найти JSON объект
        json_match = re.search(r'\{[\s\S]*\}', content)
        if json_match:
            content = json_match.group(0)
            logger.debug("JSON объект извлечён")
        
        try:
            result = json.loads(content)
            logger.debug(f"JSON успешно распарсен, ключей: {len(result)}")
            return result
        except json.JSONDecodeError as e:
            logger.warning(f"Ошибка парсинга JSON: {e}")
            logger.debug(f"Проблемный контент: {content[:200]}...")
            return {}

    def _is_new_generation(self, model: str) -> bool:
        """Reasoning-модели (o-серия, gpt-5+) — только max_completion_tokens"""
        return bool(REASONING_MODEL_RE.search(model))

    def _unsupported_param(self, error_text: str) -> Optional[str]:
        """Извлечь имя параметра из 400 unsupported_parameter (форматы OpenAI и прокси)"""
        match = re.search(r"Unsupported parameter: '(\w+)'", error_text)
        if not match:
            match = re.search(r"'param': '(\w+)'", error_text)
        return match.group(1) if match else None

    def _chat_completion(self, model: str, messages: list, max_tokens: int, temperature: Optional[float] = 0.7):
        """chat.completions.create с адаптацией параметров под поколение модели.

        Разные поколения моделей и провайдеров расходятся в параметрах:
        - новые reasoning-модели OpenAI (o1/o3/o4, gpt-5*) отвергают max_tokens
          с 400 "Use 'max_completion_tokens' instead";
        - некоторые модели/прокси (o1-mini, o1-preview) отвергают temperature != 1;
        - часть агрегаторов, наоборот, знают только старый max_tokens.

        Стратегия: проактивный выбор параметра по имени модели + реактивный
        ретрай по 400 unsupported_parameter с кэшированием решения по модели
        (одно переключение за процесс, дальше запросы идут без лишних отказов).
        """
        use_completion_tokens = self._param_adaptation.get(
            ("completion_tokens", model), self._is_new_generation(model)
        )
        drop_temperature = self._param_adaptation.get(("no_temperature", model), False)

        last_error: Optional[BadRequestError] = None
        for _ in range(3):
            params = {"model": model, "messages": messages}
            if temperature is not None and not drop_temperature:
                params["temperature"] = temperature
            if use_completion_tokens:
                params["max_completion_tokens"] = max_tokens
            else:
                params["max_tokens"] = max_tokens

            try:
                return self.client.chat.completions.create(**params)
            except BadRequestError as e:
                last_error = e
                param = self._unsupported_param(str(e))

                if param == "max_tokens" and not use_completion_tokens:
                    use_completion_tokens = True
                    self._param_adaptation[("completion_tokens", model)] = True
                    logger.warning(f"Модель {model}: max_tokens не поддерживается, повторяю с max_completion_tokens")
                    continue

                if param == "max_completion_tokens" and use_completion_tokens:
                    use_completion_tokens = False
                    self._param_adaptation[("completion_tokens", model)] = False
                    logger.warning(f"Модель {model}: max_completion_tokens не поддерживается прокси, повторяю с max_tokens")
                    continue

                if param == "temperature" and not drop_temperature:
                    drop_temperature = True
                    self._param_adaptation[("no_temperature", model)] = True
                    logger.warning(f"Модель {model}: temperature не поддерживается, повторяю без него")
                    continue

                raise

        if last_error is not None:
            raise last_error
        raise RuntimeError("Цикл адаптации завершился без ошибки — недостижимо")
    
    async def analyze_text(self, text: str) -> CompetitorAnalysis:
        """Анализ текста конкурента"""
        logger.info("=" * 50)
        logger.info("📝 АНАЛИЗ ТЕКСТА КОНКУРЕНТА")
        logger.info(f"  Длина текста: {len(text)} символов")
        logger.info(f"  Превью: {text[:100]}...")
        logger.info(f"  Модель: {self.model}")
        
        system_prompt = """Ты — эксперт по конкурентному анализу в сфере систем подсчёта посетителей (people counting, датчики трафика, retail-аналитика). Проанализируй предоставленный текст конкурента и верни структурированный JSON-ответ.

Формат ответа (строго JSON):
{
    "strengths": ["сильная сторона 1", "сильная сторона 2", ...],
    "weaknesses": ["слабая сторона 1", "слабая сторона 2", ...],
    "unique_offers": ["уникальное предложение 1", "уникальное предложение 2", ...],
    "recommendations": ["рекомендация 1", "рекомендация 2", ...],
    "summary": "Краткое резюме анализа",
    "design_score": 7,
    "animation_potential": "Оценка потенциала анимированной подачи"
}

Важно:
- Каждый массив должен содержать 3-5 пунктов
- Пиши на русском языке
- Будь конкретен и практичен в рекомендациях
- design_score от 0 до 10 — интегральная оценка дизайна и подачи материала конкурента (на основе текста: описание интерфейса, дашбордов, отчётов, визуализации данных)
- animation_potential — строка с оценкой, насколько продукт конкурента подходит для анимированной подачи: динамические дашборды, графики трафика посетителей, демо работы счётчика"""

        start_time = time.time()
        logger.info("  Отправка запроса к API...")
        
        try:
            response = self._chat_completion(
                model=self.model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": f"Проанализируй текст конкурента:\n\n{text}"}
                ],
                max_tokens=2000,
                temperature=0.7
            )
            
            elapsed = time.time() - start_time
            logger.info(f"  ✓ Ответ получен за {elapsed:.2f} сек")
            
            content = response.choices[0].message.content
            logger.info(f"  Длина ответа: {len(content)} символов")
            logger.debug(f"  Использовано токенов: {response.usage.total_tokens if response.usage else 'N/A'}")
            
            data = self._parse_json_response(content)
            
            result = CompetitorAnalysis(
                strengths=data.get("strengths", []),
                weaknesses=data.get("weaknesses", []),
                unique_offers=data.get("unique_offers", []),
                recommendations=data.get("recommendations", []),
                summary=data.get("summary", ""),
                design_score=data.get("design_score", 5),
                animation_potential=data.get("animation_potential", "")
            )
            
            logger.info(f"  Результат: {len(result.strengths)} сильных, {len(result.weaknesses)} слабых сторон")
            logger.info("=" * 50)
            
            return result
            
        except Exception as e:
            elapsed = time.time() - start_time
            logger.error(f"  ✗ Ошибка API за {elapsed:.2f} сек: {e}")
            logger.error("=" * 50)
            raise
    
    async def analyze_image(self, image_base64: str, mime_type: str = "image/jpeg") -> ImageAnalysis:
        """Анализ изображения (баннер, сайт, упаковка)"""
        logger.info("=" * 50)
        logger.info("🖼️ АНАЛИЗ ИЗОБРАЖЕНИЯ")
        logger.info(f"  Размер base64: {len(image_base64)} символов")
        logger.info(f"  MIME тип: {mime_type}")
        logger.info(f"  Модель: {self.vision_model}")
        
        system_prompt = """Ты — эксперт по визуальному маркетингу и дизайну в сфере систем подсчёта посетителей (people counting, retail-аналитика). Проанализируй изображение конкурента (баннер, сайт, упаковка товара и т.д.) и верни структурированный JSON-ответ.

Формат ответа (строго JSON):
{
    "description": "Детальное описание того, что изображено",
    "marketing_insights": ["инсайт 1", "инсайт 2", ...],
    "visual_style_score": 7,
    "visual_style_analysis": "Анализ визуального стиля конкурента",
    "recommendations": ["рекомендация 1", "рекомендация 2", ...],
    "design_score": 7,
    "animation_potential": "Оценка потенциала использования анимации"
}

Важно:
- visual_style_score от 0 до 10
- design_score от 0 до 10 — оценка качества дизайна материала в контексте рынка систем подсчёта посетителей: насколько оформление соответствует B2B/B2C ожиданиям аудитории retail-аналитики
- animation_potential — строка с оценкой потенциала анимации в подобных материалах: анимированные счётчики посетителей, динамические графики потока, живые дашборды
- Каждый массив должен содержать 3-5 пунктов
- Пиши на русском языке
- Оценивай: цветовую палитру, типографику, композицию, UX/UI элементы"""

        start_time = time.time()
        logger.info("  Отправка запроса к Vision API...")
        
        try:
            response = self._chat_completion(
                model=self.vision_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": "Проанализируй это изображение конкурента с точки зрения маркетинга и дизайна:"
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:{mime_type};base64,{image_base64}"
                                }
                            }
                        ]
                    }
                ],
                max_tokens=2000,
                temperature=0.7
            )
            
            elapsed = time.time() - start_time
            logger.info(f"  ✓ Ответ получен за {elapsed:.2f} сек")
            
            content = response.choices[0].message.content
            logger.info(f"  Длина ответа: {len(content)} символов")
            
            data = self._parse_json_response(content)
            
            result = ImageAnalysis(
                description=data.get("description", ""),
                marketing_insights=data.get("marketing_insights", []),
                visual_style_score=data.get("visual_style_score", 5),
                visual_style_analysis=data.get("visual_style_analysis", ""),
                recommendations=data.get("recommendations", []),
                design_score=data.get("design_score", 5),
                animation_potential=data.get("animation_potential", "")
            )
            
            logger.info(f"  Результат: оценка стиля {result.visual_style_score}/10, оценка дизайна {result.design_score}/10")
            logger.info(f"  Инсайтов: {len(result.marketing_insights)}, рекомендаций: {len(result.recommendations)}")
            logger.info("=" * 50)
            
            return result
            
        except Exception as e:
            elapsed = time.time() - start_time
            logger.error(f"  ✗ Ошибка Vision API за {elapsed:.2f} сек: {e}")
            logger.error("=" * 50)
            raise
    
    async def analyze_parsed_content(
        self, 
        title: Optional[str], 
        h1: Optional[str], 
        paragraph: Optional[str]
    ) -> CompetitorAnalysis:
        """Анализ распарсенного контента сайта"""
        logger.info("📄 Анализ распарсенного контента")
        logger.info(f"  Title: {title[:50] if title else 'N/A'}...")
        logger.info(f"  H1: {h1[:50] if h1 else 'N/A'}...")
        logger.info(f"  Абзац: {paragraph[:50] if paragraph else 'N/A'}...")
        
        content_parts = []
        if title:
            content_parts.append(f"Заголовок страницы (title): {title}")
        if h1:
            content_parts.append(f"Главный заголовок (H1): {h1}")
        if paragraph:
            content_parts.append(f"Первый абзац: {paragraph}")
        
        combined_text = "\n\n".join(content_parts)
        
        if not combined_text.strip():
            logger.warning("  ⚠ Контент пустой, возвращаем пустой анализ")
            return CompetitorAnalysis(
                summary="Не удалось извлечь контент для анализа",
                design_score=5,
                animation_potential=""
            )
        
        return await self.analyze_text(combined_text)
    
    async def analyze_website_screenshot(
        self,
        screenshot_base64: str,
        url: str,
        title: Optional[str] = None,
        h1: Optional[str] = None,
        first_paragraph: Optional[str] = None
    ) -> CompetitorAnalysis:
        """Комплексный анализ сайта конкурента по скриншоту"""
        logger.info("=" * 50)
        logger.info("🌐 КОМПЛЕКСНЫЙ АНАЛИЗ САЙТА")
        logger.info(f"  URL: {url}")
        logger.info(f"  Title: {title[:50] if title else 'N/A'}...")
        logger.info(f"  H1: {h1[:50] if h1 else 'N/A'}...")
        logger.info(f"  Размер скриншота: {len(screenshot_base64)} символов base64")
        logger.info(f"  Модель: {self.vision_model}")
        
        # Формируем контекст из извлечённых данных
        context_parts = [f"URL сайта: {url}"]
        if title:
            context_parts.append(f"Title страницы: {title}")
        if h1:
            context_parts.append(f"Главный заголовок (H1): {h1}")
        if first_paragraph:
            context_parts.append(f"Текст на странице: {first_paragraph[:300]}")
        
        context = "\n".join(context_parts)
        logger.debug(f"  Контекст:\n{context}")
        
        system_prompt = """Ты — эксперт по конкурентному анализу и UX/UI дизайну в сфере систем подсчёта посетителей (people counting, retail-аналитика, датчики трафика). Проанализируй скриншот сайта конкурента и верни структурированный JSON-ответ.

Формат ответа (строго JSON):
{
    "strengths": ["сильная сторона 1", "сильная сторона 2", ...],
    "weaknesses": ["слабая сторона 1", "слабая сторона 2", ...],
    "unique_offers": ["уникальное предложение/фича 1", "уникальное предложение/фича 2", ...],
    "recommendations": ["рекомендация 1", "рекомендация 2", ...],
    "summary": "Комплексное резюме анализа сайта конкурента",
    "design_score": 7,
    "animation_potential": "Оценка потенциала анимации на сайте"
}

При анализе обращай внимание на:
- Дизайн и визуальный стиль (цвета, шрифты, композиция)
- UX/UI: навигация, расположение элементов, CTA кнопки
- Контент: заголовки, тексты, призывы к действию
- Уникальные торговые предложения (УТП)
- Целевая аудитория (на кого ориентирован сайт)
- Технологичность и современность дизайна
- Продуктовую специфику: демонстрация счётчиков посетителей, отчёты по трафику, тепловые карты, интеграции с кассами и CMS

Важно:
- Каждый массив должен содержать 4-6 конкретных пунктов
- Пиши на русском языке
- Будь конкретен и практичен
- Давай actionable рекомендации
- design_score от 0 до 10 — интегральная оценка дизайна сайта (цвета, типографика, композиция, UX/UI) применительно к рынку систем подсчёта посетителей
- animation_potential — строка с оценкой потенциала анимации на сайте: микровзаимодействия, анимированные счётчики посетителей, динамические графики трафика, живые дашборды"""

        start_time = time.time()
        logger.info("  Отправка скриншота в Vision API...")
        
        try:
            response = self._chat_completion(
                model=self.vision_model,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": f"Проведи комплексный конкурентный анализ этого сайта:\n\n{context}"
                            },
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{screenshot_base64}"
                                }
                            }
                        ]
                    }
                ],
                max_tokens=3000,
                temperature=0.7
            )
            
            elapsed = time.time() - start_time
            logger.info(f"  ✓ Ответ получен за {elapsed:.2f} сек")
            
            content = response.choices[0].message.content
            logger.info(f"  Длина ответа: {len(content)} символов")
            
            data = self._parse_json_response(content)
            
            result = CompetitorAnalysis(
                strengths=data.get("strengths", []),
                weaknesses=data.get("weaknesses", []),
                unique_offers=data.get("unique_offers", []),
                recommendations=data.get("recommendations", []),
                summary=data.get("summary", ""),
                design_score=data.get("design_score", 5),
                animation_potential=data.get("animation_potential", "")
            )
            
            logger.info(f"  Результат:")
            logger.info(f"    - Сильных сторон: {len(result.strengths)}")
            logger.info(f"    - Слабых сторон: {len(result.weaknesses)}")
            logger.info(f"    - УТП: {len(result.unique_offers)}")
            logger.info(f"    - Рекомендаций: {len(result.recommendations)}")
            logger.info(f"  Резюме: {result.summary[:100]}...")
            logger.info("=" * 50)
            
            return result
            
        except Exception as e:
            elapsed = time.time() - start_time
            logger.error(f"  ✗ Ошибка Vision API за {elapsed:.2f} сек: {e}")
            logger.error("=" * 50)
            raise


# Глобальный экземпляр
logger.info("Создание глобального экземпляра OpenAI сервиса...")
openai_service = OpenAIService()
