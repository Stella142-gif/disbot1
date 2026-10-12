import discord

from bot_utilities.ai_utils import (
    generate_image_pollinations,
    check_image_cooldown,
    record_image_request,
)


class ImageRegenerateView(discord.ui.View):
    """
    View con un botón "Regenerar" que vuelve a generar una imagen con el
    mismo prompt (ya mejorado por Groq) pero una seed distinta, sin que el
    usuario tenga que volver a escribir todo. Cualquiera puede tocar el
    botón, pero cada quien está sujeto a su propio cooldown, así que no
    permite esquivar el límite de uso pidiéndole a otra persona que lo toque.
    """

    def __init__(self, *, original_prompt: str, enhanced_prompt: str):
        super().__init__(timeout=300)  # el botón deja de funcionar a los 5 min
        self.original_prompt = original_prompt
        self.enhanced_prompt = enhanced_prompt

    @discord.ui.button(label="Regenerar", emoji="🔄", style=discord.ButtonStyle.secondary)
    async def regenerate(self, interaction: discord.Interaction, button: discord.ui.Button):
        remaining = check_image_cooldown(interaction.user.id)
        if remaining > 0:
            await interaction.response.send_message(
                f"⏱️ Espera {remaining:.0f} segundos más antes de generar otra imagen.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()
        record_image_request(interaction.user.id)

        image_bytes = await generate_image_pollinations(self.enhanced_prompt)
        if image_bytes is None:
            await interaction.followup.send(
                "⚠️ No se pudo regenerar la imagen (Pollinations no respondió a tiempo). "
                "Probá de nuevo en un momento.",
                ephemeral=True,
            )
            return

        file = discord.File(fp=image_bytes, filename="imagine.png")
        embed = discord.Embed(
            title="¡Nueva variación generada!",
            description=f"**Prompt:** {self.original_prompt}",
            color=discord.Color.blurple(),
        )
        embed.set_image(url="attachment://imagine.png")
        embed.set_footer(text=f"Regenerado por {interaction.user.display_name}")

        new_view = ImageRegenerateView(
            original_prompt=self.original_prompt,
            enhanced_prompt=self.enhanced_prompt,
        )
        await interaction.followup.send(embed=embed, file=file, view=new_view)

    async def on_timeout(self):
        for item in self.children:
            item.disabled = True
