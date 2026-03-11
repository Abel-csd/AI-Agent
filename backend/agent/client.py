"""
Azure OpenAI client factory.
Centralised here so authentication logic is easy to swap out
(API key ↔ Azure AD / DefaultAzureCredential).
"""

from openai import AsyncAzureOpenAI

from backend.config import settings


def create_openai_client() -> AsyncAzureOpenAI:
    """Create an async Azure OpenAI client based on the configured auth method."""
    if settings.AUTH_METHOD == "aad":
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider

        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
        )
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            azure_ad_token_provider=token_provider,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
    else:
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=settings.AZURE_OPENAI_API_VERSION,
        )
