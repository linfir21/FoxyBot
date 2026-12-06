"""Живое общение: текстовые сообщения (кнопки + ИИ-чат), стикеры, голосовые,
фото, настроение /mood и доставка ответов админа на фидбек."""
import base64
import os
import shutil
import subprocess
import tempfile

import config
import content

from core import bot, logger
from handlers.apps import send_games
from handlers.fox import fox_fact, new_fox
from handlers.fun import _play_number_round, send_games_menu
from keyboards import _mood_keyboard
from kimi import _ai_rate_ok, ask_ai, ask_ai_image
from storage import (
    _apply_mood,
    _get_mood,
    feedback_relay,
    games,
    save_user,
    track_message,
)

# Распознавание голосовых — опциональная зависимость (SpeechRecognition + ffmpeg).
# Без них голосовые просто отвечают «не расслышал», бот продолжает работать.
try:
    import speech_recognition as sr
except ImportError:
    sr = None


# ==== Стикеры и гифки: отвечаем фырканьем (без ИИ — дёшево) ====

@bot.message_handler(content_types=['sticker', 'animation'])
def handle_fun_content(message):
    "Реакция на стикер/гифку — случайная игривая фраза."
    chat_id = message.chat.id
    save_user(chat_id, message.from_user.first_name)
    track_message(chat_id)
    bot.send_message(chat_id, content.sticker_reaction())


# ==== Голосовые сообщения: OGG → WAV (ffmpeg) → Google STT → ИИ ====

def _transcribe_voice(message) -> str | None:
    """Распознаёт голосовое. None — не получилось (или нет ffmpeg/STT)."""
    if sr is None or shutil.which('ffmpeg') is None:
        logger.warning('Голосовые недоступны: нужны SpeechRecognition и ffmpeg')
        return None
    tmp_ogg = tmp_wav = None
    try:
        file_info = bot.get_file(message.voice.file_id)
        voice_bytes = bot.download_file(file_info.file_path)
        with tempfile.NamedTemporaryFile(suffix='.ogg', delete=False) as tmp:
            tmp.write(voice_bytes)
            tmp_ogg = tmp.name
        tmp_wav = tmp_ogg + '.wav'
        subprocess.run(
            ['ffmpeg', '-y', '-i', tmp_ogg, tmp_wav],
            check=True, capture_output=True,
        )
        recognizer = sr.Recognizer()
        with sr.AudioFile(tmp_wav) as source:
            audio = recognizer.record(source)
        return recognizer.recognize_google(audio, language='ru-RU')
    except Exception as error:
        # UnknownValueError (неразборчиво) и всё остальное — одинаково: не слышим
        logger.warning(f'Не удалось распознать голосовое: {error}')
        return None
    finally:
        for path in (tmp_ogg, tmp_wav):
            if path and os.path.exists(path):
                os.remove(path)


@bot.message_handler(content_types=['voice'])
def handle_voice(message):
    """Голосовое → текст → ответ Лисёночка (история общая с текстовым чатом)."""
    chat_id = message.chat.id
    save_user(chat_id)
    track_message(chat_id)
    bot.send_chat_action(chat_id, 'typing')
    text = _transcribe_voice(message)
    if text is None:
        bot.send_message(
            chat_id, 'Фыр... не расслышала тебя. Напиши текстом, ладно? :3'
        )
        return
    logger.info(f'Распознано голосовое от {chat_id}: {text}')
    if not config.MOONSHOT_KEY:
        bot.send_message(chat_id, f'Ты сказал: «{text}»\n\nНо без API-ключа мне нечего ответить:3')
        return
    if not _ai_rate_ok(chat_id):
        bot.send_message(chat_id, 'Фыр-фыр, не так быстро! Дай мне перевести дух минутку:3')
        return
    try:
        answer = ask_ai(chat_id, text)
    except Exception as error:
        logger.error(f'Ошибка AI-запроса (голос): {error}')
        answer = 'Фыр... я запуталась в мыслях. Попробуй ещё раз:3'
    reply = f'🎤 «{text}»\n\n{answer}'
    for i in range(0, len(reply), 4096):
        bot.send_message(chat_id, reply[i:i + 4096])


# ==== Фото: kimi-k2.6 умеет vision — обсуждаем картинки ====

@bot.message_handler(content_types=['photo'])
def handle_photo(message):
    """Фото → ИИ (vision). Подпись к фото = вопрос о картинке."""
    chat_id = message.chat.id
    save_user(chat_id)
    track_message(chat_id)
    if not config.MOONSHOT_KEY:
        bot.send_message(
            chat_id,
            'Красивая картинка! Но без API-ключа я не могу её обсудить:3',
        )
        return
    if not _ai_rate_ok(chat_id):
        bot.send_message(chat_id, 'Фыр-фыр, не так быстро! Дай мне перевести дух минутку:3')
        return
    bot.send_chat_action(chat_id, 'typing')
    try:
        file_info = bot.get_file(message.photo[-1].file_id)  # максимальное качество
        image_bytes = bot.download_file(file_info.file_path)
        ext = file_info.file_path.rsplit('.', 1)[-1].lower()
        mime = {
            'jpg': 'image/jpeg', 'jpeg': 'image/jpeg',
            'png': 'image/png', 'webp': 'image/webp',
        }.get(ext, 'image/jpeg')
        prompt = message.caption or 'Что на этой картинке? Ответь коротко и по-лисьи.'
        answer = ask_ai_image(
            prompt, base64.b64encode(image_bytes).decode(), mime
        )
    except Exception as error:
        logger.error(f'Ошибка обработки фото: {error}')
        answer = 'Фыр... мои лисьи глазки подвели. Попробуй ещё раз:3'
    # reasoning может съесть весь бюджет: content выходит пустым — не молчим
    if not answer.strip():
        answer = 'Фыр... у меня слова застряли в горлышке. Попробуй ещё раз:3'
    for i in range(0, len(answer), 4096):
        bot.send_message(chat_id, answer[i:i + 4096])



# ==== Настроение лисёнка (/mood): меню с кнопками ====

@bot.message_handler(commands=['mood'])
def mood_cmd(message):
    """Настроение лисёнка: меню с кнопками или /mood playful|romantic|calm.

    Сохраняет выбор в SQLite и подмешивает суффикс к системному промпту.
    Если диалог уже идёт — обновляет промпт на лету, контекст не теряется.
    """
    chat_id = message.chat.id
    arg = message.text[len('/mood'):].strip().lower()
    if arg and arg not in config.MOODS:
        bot.send_message(chat_id, 'Фыр! Такого настроения у меня нет:3')
        arg = ''
    if not arg:
        current = _get_mood(chat_id)
        current_name = content.MOOD_NAMES.get(current, 'обычное')
        bot.send_message(
            chat_id,
            f'Сейчас у меня настроение «{current_name}». Выбери, какой мне быть:',
            reply_markup=_mood_keyboard(current),
        )
        return
    name = _apply_mood(chat_id, arg)
    bot.send_message(chat_id, f'Фыр! Теперь у меня настроение «{name}» 🦊')
    logger.info(f'Настроение чата {chat_id}: {arg}')


@bot.callback_query_handler(func=lambda call: call.data.startswith('mood:'))
def mood_callback(call):
    """Выбор настроения по inline-кнопке: переключает и обновляет меню."""
    chat_id = call.message.chat.id
    mood = call.data.split(':', 1)[1]
    mood = None if mood == 'none' else mood
    name = _apply_mood(chat_id, mood)
    bot.answer_callback_query(call.id, f'Теперь я «{name}» 🦊')
    bot.edit_message_text(
        f'Сейчас у меня настроение «{name}». Выбери, какой мне быть:',
        chat_id=chat_id,
        message_id=call.message.message_id,
        reply_markup=_mood_keyboard(mood),
    )
    logger.info(f'Настроение чата {chat_id}: {mood}')


@bot.message_handler(content_types=['text'])
def say_hi(message):
    """Обработчик текстовых сообщений: кнопки, игра и ИИ-болтовня."""
    chat = message.chat
    chat_id = chat.id
    text = message.text
    save_user(chat_id)
    track_message(chat_id)
    logger.info(f'Получено сообщение от {chat_id}: {text}')

    # Ответ админа на фидбек (реплаем на пересланное сообщение)
    relay = message.reply_to_message
    if (relay is not None and message.from_user.id == config.ADMIN_ID
            and relay.message_id in feedback_relay):
        target = feedback_relay[relay.message_id]
        try:
            bot.send_message(target, f'💌 Ответ от Лисёночка:\n\n{text}')
            bot.send_message(chat_id, 'Ответ отправлен ✔️')
            logger.info(f'Ответ админа доставлен в чат {target}')
        except Exception as error:
            bot.send_message(chat_id, f'Не доставлено: {error}')
            logger.warning(f'Ответ админа не доставлен в {target}: {error}')
        return

    # Команды обрабатываются своими хендлерами; сюда — только кнопки и болтовня
    if text.startswith('/'):
        return

    # Кнопки с готовыми фразами
    if text == 'Фыр ❤️':
        bot.send_message(chat_id=chat_id, text=content.tender_phrase())
        logger.info(f'Отправлена нежность в чат {chat_id}')
        return

    if text == 'Горяченькое 🔥':
        bot.send_message(chat_id=chat_id, text=content.spicy_phrase())
        logger.info(f'Отправлено горяченькое в чат {chat_id}')
        return

    if text == 'Лисёночек:3':
        new_fox(message)
        return

    if text == '🎮 Игры APK':
        send_games(message)
        return

    if text == 'Лисий факт 🦊📚':
        fox_fact(message)
        return

    if text == '🎮 Игры':
        send_games_menu(chat_id)
        return

    if text == '🦊 Что я умею':
        bot.send_message(
            chat_id,
            content.HELP_TEXT.format(name=message.from_user.first_name),
            parse_mode='HTML',
        )
        return

    # Активная игра: любой текст в «Угадай число» трактуем как попытку
    if _play_number_round(
        chat_id, text, name=getattr(message.from_user, 'first_name', None)
    ):
        return

    # Всё остальное уходит в ИИ-чат
    if not config.MOONSHOT_KEY:
        bot.send_message(
            chat_id=chat_id,
            text=('Привет, я Твоя Лисичка! Нажми Лисёночек:3, и я покажу тебе лису. '
                  'Или нажми на кнопочку, и я покажу тебе любовь:3'),
        )
        return

    if not _ai_rate_ok(chat_id):
        bot.send_message(chat_id, 'Фыр-фыр, не так быстро! Дай мне перевести дух минутку:3')
        return

    bot.send_chat_action(chat_id, 'typing')
    try:
        answer = ask_ai(chat_id, text)
    except Exception as error:
        logger.error(f'Ошибка AI-запроса: {error}')
        answer = 'Фыр... я запуталась в мыслях. Попробуй ещё раз:3'
    # лимит Telegram — 4096 символов на сообщение
    for i in range(0, len(answer), 4096):
        bot.send_message(chat_id, answer[i:i + 4096])
