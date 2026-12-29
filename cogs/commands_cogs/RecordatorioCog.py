import asyncio
import logging

import discord
from discord.ext import commands

from bot_utilities.config_loader import load_active_channels

logger = logging.getLogger(__name__)

# Límites para no saturar canales ni chocar con los rate limits de Discord
INTERVALO_MINIMO = 5          # segundos
INTERVALO_MAXIMO = 86_400     # 24 horas
VECES_MAXIMO = 100
MAX_MENSAJE_LEN = 2000


class RepetirCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.tarea: asyncio.Task | None = None

    def cog_unload(self):
        if self.tarea and not self.tarea.done():
            self.tarea.cancel()

    async def _obtener_canal(self, channel_id: int):
        canal = self.bot.get_channel(channel_id)
        if canal is not None:
            return canal
        try:
            return await self.bot.fetch_channel(channel_id)
        except discord.HTTPException:
            return None

    async def repetir_mensaje(self, mensaje: str, intervalo: int, veces: int):
        # Se permiten menciones en todas las rondas (sujeto a permisos del bot)
        menciones = discord.AllowedMentions(
            everyone=True,
            users=True,
            roles=True,
        )

        try:
            for ronda in range(veces):
                canales_activos = await asyncio.to_thread(load_active_channels)

                for channel_id in canales_activos:
                    canal = await self._obtener_canal(int(channel_id))
                    if canal is None or not isinstance(canal, discord.abc.Messageable):
                        continue
                    try:
                        await canal.send(mensaje, allowed_mentions=menciones)
                    except discord.HTTPException as e:
                        logger.warning("(Repetir) No se pudo enviar en %s: %s", channel_id, e)

                if ronda < veces - 1:
                    await asyncio.sleep(intervalo)
        except asyncio.CancelledError:
            logger.info("(Repetir) Tarea cancelada.")
            raise

    @commands.hybrid_command(
        name="repetir",
        description="Repite un mensaje en todos los canales activos (solo el dueño)",
    )
    @discord.app_commands.describe(
        mensaje="Texto a enviar (máx. 2000 caracteres)",
        intervalo="Segundos entre envíos (5 a 86400)",
        veces="Cuántas veces (máximo 100)",
    )
    @commands.is_owner()
    async def repetir(
        self,
        ctx: commands.Context,
        mensaje: str,
        intervalo: commands.Range[int, INTERVALO_MINIMO, INTERVALO_MAXIMO] = 300,
        veces: commands.Range[int, 1, VECES_MAXIMO] = 10,
    ):
        if not mensaje.strip() or len(mensaje) > MAX_MENSAJE_LEN:
            await ctx.send(
                f"El mensaje debe tener entre 1 y {MAX_MENSAJE_LEN} caracteres.",
                ephemeral=True,
            )
            return

        if self.tarea and not self.tarea.done():
            await ctx.send("Ya hay una repetición en marcha. Usa /detener primero.", ephemeral=True)
            return

        canales_activos = await asyncio.to_thread(load_active_channels)
        if not canales_activos:
            await ctx.send("No hay canales activos. Usa /toggleactive en alguno.", ephemeral=True)
            return

        self.tarea = asyncio.create_task(self.repetir_mensaje(mensaje, intervalo, veces))
        await ctx.send(
            f"Enviando {veces} veces, cada {intervalo} segundos. Usa /detener para pararlo.",
            ephemeral=True,
        )

    @commands.hybrid_command(
        name="detener",
        description="Detiene el mensaje repetido (solo el dueño)",
    )
    @commands.is_owner()
    async def detener(self, ctx: commands.Context):
        if not self.tarea or self.tarea.done():
            await ctx.send("No hay ninguna repetición en marcha.", ephemeral=True)
            return
        self.tarea.cancel()
        await ctx.send("Repetición detenida.", ephemeral=True)

    async def cog_command_error(self, ctx: commands.Context, error: commands.CommandError):
        if isinstance(error, commands.NotOwner):
            await ctx.send("Solo el dueño del bot puede usar este comando.", ephemeral=True)
            return
        if isinstance(error, commands.RangeError):
            await ctx.send("Uno de los valores numéricos está fuera del rango permitido.", ephemeral=True)
            return
        logger.error("Error en RepetirCog (%s): %s", ctx.command, error)


async def setup(bot: commands.Bot):
    await bot.add_cog(RepetirCog(bot))
