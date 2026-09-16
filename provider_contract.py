"""Verified provider extension point; no guessed endpoints or browser sessions."""
from dataclasses import dataclass, field
import os
from adapters import OfficialAdapter


@dataclass(repr=False)
class ProviderSecrets:
    client_id: str = field(repr=False)
    client_secret: str = field(repr=False)
    access_token: str = field(repr=False)
    refresh_token: str = field(repr=False)

    def __repr__(self):
        return '<ProviderSecrets redacted>'

    @classmethod
    def from_environment(cls, platform):
        if platform not in ('douyin','xiaohongshu'):
            raise ValueError('Unknown provider')
        prefix = 'MEIHUA_' + platform.upper() + '_'
        return cls(*(os.environ.get(prefix + k, '') for k in
                     ('CLIENT_ID','CLIENT_SECRET','ACCESS_TOKEN','REFRESH_TOKEN')))


# Add only reviewed official implementations here after endpoint/scope validation.
# Factory signature: (root, platform, secrets) -> PublishingAdapter.
VERIFIED_FACTORIES = {}


def official_adapter(root, platform):
    factory = VERIFIED_FACTORIES.get(platform)
    if factory is None:
        return OfficialAdapter(platform)
    adapter = factory(root, platform, ProviderSecrets.from_environment(platform))
    for method in ('capabilities','submit','lookup','metrics'):
        if not callable(getattr(adapter, method, None)):
            raise ValueError('Provider contract incomplete')
    if not hasattr(adapter, 'supports_idempotency'):
        raise ValueError('Idempotency capability required')
    return adapter
