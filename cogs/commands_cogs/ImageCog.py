import discord
from discord.ext import commands

from ..common import current_language
from bot_utilities.ai_utils import (
    enhance_image_prompt,
    generate_image_pollinations,
    check_image_cooldown,
    record_image_request,
)
from bot_utilities.image_view import ImageRegenerateView


class ImageCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @commands.hybrid_command(name="imagine", description=current_language["imagine"])
    @discord.app_commands.describe(prompt="Qué quieres que se genere en la imagen")
    async def imagine(self, ctx, *, prompt: str):
        remaining = check_image_cooldown(ctx.author.id)
        if remaining > 0:
            await ctx.send(
                f"⏱️ Espera {remaining:.0f} segundos más antes de generar otra imagen."
            )
            return

        await ctx.defer()
        record_image_request(ctx.author.id)

        # 1. Groq mejora/detalla el prompt del usuario (más vívido, en inglés)
        enhanced_prompt = await enhance_image_prompt(prompt)

        # 2. Pollinations genera la imagen a partir del prompt ya mejorado
        image_bytes = await generate_image_pollinations(enhanced_prompt)

        if image_bytes is None:
            await ctx.send(
                "⚠️ No se pudo generar la imagen (Pollinations no respondió o "
                "tardó demasiado). Probá de nuevo en un momento."
            )
            return

        file = discord.File(fp=image_bytes, filename="imagine.png")
        embed = discord.Embed(
            title=current_language["imagine_msg"],
            description=f"**Prompt:** {prompt}",
            color=discord.Color.blurple(),
        )
        embed.set_image(url="attachment://imagine.png")
        embed.set_footer(text=f"Pedido por {ctx.author.display_name}")

        view = ImageRegenerateView(original_prompt=prompt, enhanced_prompt=enhanced_prompt)

        await ctx.send(embed=embed, file=file, view=view)


async def setup(bot):
    await bot.add_cog(ImageCog(bot))
