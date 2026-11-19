import discord
from discord.ext import commands


def build_server_pages(guilds, max_chars=1800):
    """
    Arma el listado de servidores en "páginas" de texto que entren en un
    mensaje de Discord (límite de 2000 caracteres por mensaje).
    """
    lines = []
    for guild in sorted(guilds, key=lambda g: g.member_count or 0, reverse=True):
        lines.append(
            f"**{discord.utils.escape_markdown(guild.name)}**\n"
            f"ID: `{guild.id}` | Miembros: {guild.member_count} | Dueño: `{guild.owner_id}`"
        )

    pages, current = [], ""
    for line in lines:
        # +2 por el salto de línea doble que separa cada servidor
        if current and len(current) + len(line) + 2 > max_chars:
            pages.append(current)
            current = ""
        current += ("\n\n" if current else "") + line
    if current:
        pages.append(current)
    return pages


class ServersCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="servers", description="Lista los servidores donde está el bot (solo el dueño)")
    @commands.is_owner()
    async def servers(self, ctx):
        guilds = self.bot.guilds
        pages = build_server_pages(guilds)
        header = f"📋 El bot está en **{len(guilds)}** servidores:\n\n"

        if not pages:
            await ctx.send("El bot no está en ningún servidor.", ephemeral=True)
            return

        for index, page in enumerate(pages):
            await ctx.send((header if index == 0 else "") + page, ephemeral=True)

    @servers.error
    async def servers_error(self, ctx, error):
        if isinstance(error, commands.NotOwner):
            await ctx.send("Este comando es solo para el dueño del bot.", ephemeral=True)
        else:
            raise error


async def setup(bot):
    await bot.add_cog(ServersCog(bot))
