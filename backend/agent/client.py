"""
Azure OpenAI client factory.
Centralised here so authentication logic is easy to swap out
(API key ↔ Azure AD / DefaultAzureCredential).
"""

from openai import AsyncAzureOpenAI, AsyncOpenAI

from backend.config import settings


def create_custom_client(config: dict):
    if config["provider"] == "azure":
        return AsyncAzureOpenAI(
            azure_endpoint=config["endpoint"],
            api_key=config["api_key"],
            api_version=config["api_version"],
        )
    return AsyncOpenAI(base_url=config["endpoint"], api_key=config["api_key"])


def create_openai_client(api_version: str = None) -> AsyncAzureOpenAI:
    """Create an async Azure OpenAI client based on the configured auth method.

    Parameters
    ----------
    api_version : override the default API version (used for GPT-5.4 deployments)
    """
    version = api_version or settings.CUA_API_VERSION
    if settings.AUTH_METHOD == "aad":
        from azure.identity import DefaultAzureCredential, get_bearer_token_provider

        token_provider = get_bearer_token_provider(
            DefaultAzureCredential(), "https://cognitiveservices.azure.com/.default"
        )
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            azure_ad_token_provider=token_provider,
            api_version=version,
        )
    else:
        return AsyncAzureOpenAI(
            azure_endpoint=settings.AZURE_OPENAI_ENDPOINT,
            api_key=settings.AZURE_OPENAI_API_KEY,
            api_version=version,
        )
