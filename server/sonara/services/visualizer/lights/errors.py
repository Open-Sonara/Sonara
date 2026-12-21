"""What went wrong with a light, as a code and a sentence. Never what the device answered: that is a stranger's text, and it
may repeat a key."""

from __future__ import annotations

__all__ = ["CODES", "LightError", "status_of"]

# code -> (status of the light, what people read)
CODES: dict[str, tuple[str, str]] = {
    "dns": ("unreachable", "This name can't be found from the server. Enter the IP address (names ending in .local "
                           "usually don't work from a container)."),
    "unreachable": ("unreachable", "Nothing answers at this address."),
    "timeout": ("unreachable", "It didn't answer in time."),
    "address_loopback": ("refused", "This address points at the server itself. Enter the device's address in your network."),
    "address_reserved": ("refused", "This address belongs to a reserved network."),
    "address_public": ("refused", "This kind of device is only reached in your own network. Enter its private address."),
    "address_plain_http": ("refused", "Use https:// for an address on the internet: the key would travel readable."),
    "unauthorized": ("refused", "It refused the key or token."),
    "certificate_unknown": ("refused", "Its certificate isn't trusted. Check that this is your device, then accept its fingerprint."),
    "certificate_changed": ("refused", "Its certificate isn't the one that was accepted. If you reset or replaced the device, check "
                                       "it and accept it again."),
    "certificate_other": ("refused", "Its certificate belongs to another bridge than the one that was paired."),
    "redirected": ("refused", "It points to another address. Enter the one it really has."),
    "wrong_device": ("refused", "Something answers at this address, but not this kind of device."),
    "bad_answer": ("failing", "It answered something Sonara can't read."),
    "too_large": ("failing", "It answered with more than Sonara reads."),
    "rejected": ("failing", "It didn't accept the command."),
    "overloaded": ("failing", "It gets more commands than it can take."),
    "in_use_elsewhere": ("failing", "Another program is sending colors to it. Sonara doesn't fight over it."),
    "overridden": ("failing", "It's set to ignore live colors (WLED: \"Override\"). Turn that off on the device."),
    "not_listening": ("failing", "It doesn't show live colors. Turn on \"Receive UDP realtime\" in WLED's sync settings, or choose "
                                 "the calm way for this light."),
    "nothing_to_light": ("failing", "It has no light with adjustable brightness that is part of a zone."),
    "zones_gone": ("failing", "The lights of its zones aren't there any more. Check the device again and save its zones."),
    "failed": ("failing", "Something went wrong with it."),
}  # fmt: skip


class LightError(Exception):
    """``code`` is one of :data:`CODES`. ``details``: facts for the page (a certificate's fingerprint), never a secret."""

    def __init__(self, code: str, details: dict[str, str] | None = None) -> None:
        super().__init__(code)
        self.code = code if code in CODES else "failed"
        self.details = details or {}

    @property
    def message(self) -> str:
        return CODES[self.code][1]

    @property
    def status(self) -> str:
        return CODES[self.code][0]


def status_of(code: str) -> str:
    return CODES.get(code, CODES["failed"])[0]
