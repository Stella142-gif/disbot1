import os
from typing import Any

import discord
from aiohttp import web
from discord.ext import commands
from dotenv import load_dotenv

from cogs import COMMANDS, EVENT_HANDLERS
from bot_utilities.config_loader import config

load_dotenv('.env')


async def start_health_server() -> None:
    """
    Mini servidor HTTP para plataformas como Render que, si el servicio es
    un "Web Service", exigen que el proceso escuche en un puerto (variable
    de entorno PORT). Sin esto, Render marca el deploy como fallido
    ("No open ports detected") y reinicia el bot una y otra vez.
    Solo se activa si existe la variable PORT, así que en tu PC no hace nada.
    """
    port = os.getenv('PORT')
    if not port:
        return

    async def health(_request: web.Request) -> web.Response:
        return web.Response(text="OK")

    app = web.Application()
    app.router.add_get('/', health)
    app.router.add_get('/health', health)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', int(port))
    await site.start()
    discord.client._log.info(f"Health server escuchando en el puerto {port}")


class AIBot(commands.AutoShardedBot):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        if config.get('AUTO_SHARDING', True):
            super().__init__(*args, **kwargs)
        else:
            super().__init__(shard_count=1, *args, **kwargs)

    async def setup_hook(self) -> None:
        # Primero el servidor de salud, para que Render detecte el puerto
        # lo antes posible, antes de cargar cogs y sincronizar comandos.
        await start_health_server()
        for cog in COMMANDS:
            cog_name = cog.split('.')[-1]
            discord.client._log.info(f"Loaded Command {cog_name}")
            await self.load_extension(f"{cog}")
        for cog in EVENT_HANDLERS:
            cog_name = cog.split('.')[-1]
            discord.client._log.info(f"Loaded Event Handler {cog_name}")
            await self.load_extension(f"{cog}")
        print('If syncing commands is taking longer than usual you are being ratelimited')
        await self.tree.sync()
        discord.client._log.info(f"Loaded {len(self.commands)} commands")

bot = AIBot(command_prefix=[], intents=discord.Intents.all(), help_command=None)

TOKEN = os.getenv('DISCORD_TOKEN')

if TOKEN is None:
    print("\033[31mLooks like you haven't properly set up a Discord token environment variable in the `.env` file. (Secrets on replit)\033[0m")
    print("\033[33mNote: If you don't have a Discord token environment variable, you will have to input it every time. \033[0m")
    TOKEN = input("Please enter your Discord token: ")

bot.run(TOKEN, reconnect=True)
