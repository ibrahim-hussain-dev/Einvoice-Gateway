from tests.fake_zatca_server import FakeZatcaServer
from zatca.library import LibraryAdapter


class OfflineLibraryAdapter(LibraryAdapter):
    """The real library and real signing, with ZATCA's server replaced. Used by the command tests."""

    def __init__(self):
        super().__init__(http_client=FakeZatcaServer().client())
