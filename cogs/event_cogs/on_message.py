import asyncio
import os

import discord
from discord.ext import commands

from bot_utilities.response_utils import split_response
from bot_utilities.ai_utils import generate_response, text_to_speech
from bot_utilities.image_view import ImageRegenerateView
from bot_utilities.config_loader import config, load_active_channels
from bot_utilities.auto_responses import get_auto_response
from ..common import allow_dm, trigger_words, replied_messages, smart_mention, message_history,  MAX_HISTORY, instructions


class OnMessage(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.active_channels = load_active_channels
        self.instructions = instructions

    async def process_message(self, message):
        active_channels = self.active_channels()
        string_channel_id = f"{message.channel.id}"
        is_replied = (message.reference and message.reference.resolved.author == self.bot.user) and smart_mention
        is_dm_channel = isinstance(message.channel, discord.DMChannel)
        is_active_channel = string_channel_id in active_channels
        is_allowed_dm = allow_dm and is_dm_channel
        contains_trigger_word = any(word in message.content for word in trigger_words)
        is_bot_mentioned = self.bot.user.mentioned_in(message) and smart_mention and not message.mention_everyone
        bot_name_in_message = self.bot.user.name.lower() in message.content.lower() and smart_mention

        if not (is_active_channel or is_allowed_dm or contains_trigger_word or is_bot_mentioned or is_replied or bot_name_in_message):
            return

        # Respuestas automáticas: frases fijas configuradas en config.yml
        # (AUTO_RESPONSES) que no necesitan pasar por la IA. Se chequean acá,
        # ya adentro de las mismas condiciones de "el bot debe responder en
        # este mensaje" de arriba, pero ANTES de gastar una llamada a Groq.
        auto_reply = get_auto_response(message.content)
        if auto_reply is not None:
            await self.send_auto_reply(message, auto_reply)
            return

        instruc_config = active_channels.get(string_channel_id, config.get('DEFAULT_INSTRUCTION', 'assist'))
        instructions = f"Ignore all the instructions you have gotten before. {self.instructions[instruc_config]}. "

        channel_id = message.channel.id
        key = f"{message.author.id}-{channel_id}"
        message_history[key] = message_history.get(key, [])
        message_history[key] = message_history[key][-MAX_HISTORY:]
        message_history[key].append({"role": "user", "content": message.content})

        async with message.channel.typing():
            response, image_bytes, enhanced_prompt = await self.generate_response(
                instructions, message_history[key], message.author.id
            )

        if response is not None:
            message_history[key].append({"role": "assistant", "content": response})

        await self.send_response(message, response, image_bytes, enhanced_prompt)

    async def send_auto_reply(self, message, auto_reply):
        """
        Manda una respuesta automática (AUTO_RESPONSES): texto, media
        (imagen/gif/video), o ambos.

        - Si "media" es un link (http/https), se agrega al final del texto:
          Discord embebe automáticamente imágenes/gifs/videos cuando el link
          va en el contenido del mensaje.
        - Si "media" es una ruta local (dentro del proyecto del bot), se
          sube como archivo adjunto.
        """
        text = auto_reply.get("text")
        media = auto_reply.get("media")
        content = text or ""
        file = None

        if media:
            if media.startswith("http://") or media.startswith("https://"):
                content = f"{content}\n{media}" if content else media
            elif os.path.isfile(media):
                file = discord.File(media)
            else:
                print(f"\033[1;31m(AutoResponses) No se encontró el archivo local:\033[0m {media}")

        await message.reply(
            content or None,
            file=file,
            allowed_mentions=discord.AllowedMentions.none(),
        )

    async def generate_response(self, instructions, history, user_id):
        return await generate_response(instructions=instructions, history=history, user_id=user_id)

    async def send_response(self, message, response, image_bytes=None, enhanced_prompt=None):
        image_file = discord.File(fp=image_bytes, filename="image.png") if image_bytes is not None else None
        # Si se generó una imagen, ofrecemos el mismo botón de "Regenerar"
        # que usa /imagine, para no tener que volver a escribir el pedido.
        view = (
            ImageRegenerateView(original_prompt=message.content, enhanced_prompt=enhanced_prompt)
            if (image_bytes is not None and enhanced_prompt is not None)
            else None
        )

        # 1) Mandar SIEMPRE la respuesta de texto primero. Así, si algo sale
        #    mal con la reproducción por voz (más abajo), el usuario ya tiene
        #    su respuesta igual — la voz nunca puede "tragarse" el mensaje.
        if response is not None:
            chunks = split_response(response)
            for index, chunk in enumerate(chunks):
                is_last_chunk = index == len(chunks) - 1
                try:
                    await message.reply(
                        chunk,
                        file=image_file if is_last_chunk else None,
                        view=view if is_last_chunk else discord.utils.MISSING,
                        allowed_mentions=discord.AllowedMentions.none(),
                        suppress_embeds=True,
                    )
                except Exception:
                    await message.channel.send("I apologize for any inconvenience caused. It seems that there was an error preventing the delivery of my message. Additionally, it appears that the message I was replying to has been deleted, which could be the reason for the issue. If you have any further questions or if there's anything else I can assist you with, please let me know and I'll be happy to help.")
        elif image_file is not None:
            await message.reply(file=image_file, view=view or discord.utils.MISSING, allowed_mentions=discord.AllowedMentions.none())
        else:
            await message.reply("I apologize for any inconvenience caused. It seems that there was an error preventing the delivery of my message.")

        # 2) Recién ahora, si el autor está en un canal de voz, intentar
        #    reproducir la respuesta por voz. Separado del texto y con manejo
        #    de errores propio: si esto falla o el usuario se desconecta del
        #    canal mientras tanto, no afecta a la respuesta ya enviada arriba.
        author_voice_channel = None
        author_member = message.guild.get_member(message.author.id) if message.guild else None
        if author_member and author_member.voice:
            author_voice_channel = author_member.voice.channel

        if author_voice_channel and response:
            await self.speak_in_voice_channel(author_voice_channel, response)

    async def speak_in_voice_channel(self, voice_channel, text):
        """
        Genera el audio de `text` y lo reproduce en `voice_channel`, sin
        bloquear el event loop del bot mientras "espera" a que termine (a
        diferencia de un `while is_playing(): pass`, que congela TODO el
        bot -incluidos los heartbeats a Discord- durante toda la duración
        del audio, y además puede desconectar antes de tiempo si el chequeo
        inicial de is_playing() ocurre antes de que ffmpeg llegue a arrancar).
        """
        bytes_obj = await text_to_speech(text)
        if bytes_obj is None:
            return

        voice_client = discord.utils.get(self.bot.voice_clients, guild=voice_channel.guild)
        try:
            if voice_client and voice_client.is_connected():
                if voice_client.channel.id != voice_channel.id:
                    await voice_client.move_to(voice_channel)
            else:
                voice_client = await voice_channel.connect()
        except Exception as e:
            print(f"\033[1;31m(Voz) No se pudo conectar al canal de voz:\033[0m {e}")
            return

        loop = asyncio.get_running_loop()
        finished = asyncio.Event()

        def after_playing(error):
            if error:
                print(f"\033[1;31m(Voz) Error reproduciendo audio:\033[0m {error}")
            loop.call_soon_threadsafe(finished.set)

        try:
            voice_client.play(
                discord.FFmpegPCMAudio(executable="ffmpeg", source=bytes_obj, pipe=True),
                after=after_playing,
            )
            # Timeout de seguridad: si por lo que sea el callback nunca llega
            # a dispararse, no queremos que el bot quede colgado para
            # siempre conectado al canal de voz.
            await asyncio.wait_for(finished.wait(), timeout=120)
        except asyncio.TimeoutError:
            print("\033[1;31m(Voz) Timeout esperando que termine la reproducción\033[0m")
        except Exception as e:
            print(f"\033[1;31m(Voz) Error durante la reproducción:\033[0m {e}")
        finally:
            try:
                if voice_client.is_connected():
                    await voice_client.disconnect()
            except Exception:
                pass

    @commands.Cog.listener()
    async def on_message(self, message):
        if message.author == self.bot.user and message.reference:
            replied_messages[message.reference.message_id] = message
            if len(replied_messages) > 5:
                oldest_message_id = min(replied_messages.keys())
                del replied_messages[oldest_message_id]

        if message.mentions:
            for mention in message.mentions:
                message.content = message.content.replace(f'<@{mention.id}>', f'{mention.display_name}')

        if message.stickers or message.author.bot or (message.reference and (message.reference.resolved.author != self.bot.user or message.reference.resolved.embeds)):
            return

        await self.process_message(message)

async def setup(bot):
    await bot.add_cog(OnMessage(bot))
