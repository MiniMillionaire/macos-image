#include <CommonCrypto/CommonCryptor.h>
#include <CommonCrypto/CommonDigest.h>
#include <openssl/bn.h>
#include <arpa/inet.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

static void require(int valid, const char *message) {
    if (!valid) { fprintf(stderr, "%s\n", message); exit(1); }
}

static void transfer(int fd, void *data, size_t size, int writing) {
    uint8_t *bytes = data;
    while (size) {
        ssize_t count = writing ? write(fd, bytes, size) : read(fd, bytes, size);
        if (count <= 0) { fprintf(stderr, "Incomplete RFB transfer\n"); exit(3); }
        bytes += count;
        size -= (size_t)count;
    }
}

static uint32_t integer32(const uint8_t *bytes) {
    return ((uint32_t)bytes[0] << 24) | ((uint32_t)bytes[1] << 16) |
           ((uint32_t)bytes[2] << 8) | bytes[3];
}

static void authenticate_ard(int fd, const char *password) {
    uint8_t header[4], modulusBytes[512], peerBytes[512], publicBytes[512], sharedBytes[512];
    transfer(fd, header, sizeof(header), 0);
    unsigned generator = ((unsigned)header[0] << 8) | header[1];
    unsigned size = ((unsigned)header[2] << 8) | header[3];
    require(size >= 16 && size <= 512 && generator > 1 && strlen(password) < 64, "Invalid ARD parameters");
    transfer(fd, modulusBytes, size, 0);
    transfer(fd, peerBytes, size, 0);
    BN_CTX *context = BN_CTX_new();
    BIGNUM *modulus = BN_bin2bn(modulusBytes, size, NULL), *peer = BN_bin2bn(peerBytes, size, NULL);
    BIGNUM *base = BN_new(), *secret = BN_new(), *public = BN_new(), *shared = BN_new();
    BIGNUM *limit = modulus ? BN_dup(modulus) : NULL;
    require(context && modulus && peer && base && secret && public && shared && limit, "ARD allocation failed");
    require(BN_sub_word(limit, 1) && BN_set_word(base, generator) &&
            BN_cmp(peer, BN_value_one()) > 0 && BN_cmp(peer, limit) < 0 && BN_cmp(base, limit) < 0,
            "Invalid ARD peer key");
    require(BN_sub_word(limit, 2) && BN_priv_rand_range(secret, limit) && BN_add_word(secret, 2) &&
            BN_mod_exp(public, base, secret, modulus, context) &&
            BN_mod_exp(shared, peer, secret, modulus, context) &&
            BN_bn2binpad(public, publicBytes, size) == (int)size &&
            BN_bn2binpad(shared, sharedBytes, size) == (int)size, "ARD key exchange failed");
    uint8_t key[CC_MD5_DIGEST_LENGTH], plain[128], encrypted[128];
    CC_MD5(sharedBytes, size, key);
    arc4random_buf(plain, sizeof(plain));
    memcpy(plain, "admin", 6);
    memcpy(plain + 64, password, strlen(password) + 1);
    size_t produced = 0;
    require(CCCrypt(kCCEncrypt, kCCAlgorithmAES, kCCOptionECBMode, key, sizeof(key), NULL,
                    plain, sizeof(plain), encrypted, sizeof(encrypted), &produced) == kCCSuccess &&
            produced == sizeof(encrypted), "ARD encryption failed");
    transfer(fd, encrypted, sizeof(encrypted), 1);
    transfer(fd, publicBytes, size, 1);
    BN_clear_free(secret); BN_clear_free(shared);
    BN_free(modulus); BN_free(peer); BN_free(base); BN_free(public); BN_free(limit); BN_CTX_free(context);
}

int main(int argc, char **argv) {
    require(argc == 3, "Usage: vnc-smoke IP password");
    int fd = socket(AF_INET, SOCK_STREAM, 0);
    require(fd >= 0, "Create socket failed");
    struct timeval timeout = {8, 0};
    require(setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) == 0, "Receive timeout failed");
    require(setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) == 0, "Send timeout failed");
    struct sockaddr_in address = {.sin_family = AF_INET, .sin_port = htons(5900)};
    require(inet_pton(AF_INET, argv[1], &address.sin_addr) == 1, "Invalid IP");
    if (connect(fd, (struct sockaddr *)&address, sizeof(address)) != 0) {
        perror("VNC connect");
        close(fd);
        return 3;
    }
    uint8_t banner[12];
    transfer(fd, banner, sizeof(banner), 0);
    require(memcmp(banner, "RFB 003.", 8) == 0, "Unexpected RFB version");
    char version[] = "RFB 003.008\n";
    transfer(fd, version, 12, 1);
    uint8_t count = 0, types[255];
    transfer(fd, &count, 1, 0);
    require(count > 0, "No RFB security types");
    transfer(fd, types, count, 0);
    const char *method = getenv("VNC_AUTH");
    uint8_t selected = method && strcmp(method, "ard") == 0 ? 30 : 2;
    require(memchr(types, selected, count) != NULL, "Configured VNC authentication unavailable");
    transfer(fd, &selected, 1, 1);
    if (selected == 30) {
        authenticate_ard(fd, argv[2]);
    } else {
        uint8_t challenge[16], response[16], key[8] = {0};
        transfer(fd, challenge, sizeof(challenge), 0);
        size_t length = strlen(argv[2]);
        for (size_t i = 0; i < 8 && i < length; i++) {
            uint8_t value = (uint8_t)argv[2][i];
            for (int bit = 0; bit < 8; bit++) key[i] |= ((value >> bit) & 1) << (7 - bit);
        }
        size_t produced = 0;
        require(CCCrypt(kCCEncrypt, kCCAlgorithmDES, kCCOptionECBMode, key, sizeof(key), NULL,
                        challenge, sizeof(challenge), response, sizeof(response), &produced) == kCCSuccess
                && produced == sizeof(response), "VNC challenge encryption failed");
        transfer(fd, response, sizeof(response), 1);
    }
    uint8_t result[4];
    transfer(fd, result, sizeof(result), 0);
    uint32_t status = integer32(result);
    if (status != 0) {
        printf("{\"authenticated\":false,\"status\":%u}\n", status);
        close(fd);
        return 2;
    }
    const char *scope = getenv("VNC_AUTH_ONLY");
    if (scope && strcmp(scope, "stock-protections-no-screen-recording") == 0) {
        printf("{\"authenticated\":true,\"securityType\":%u}\n", selected);
        close(fd);
        return 0;
    }
    uint8_t shared = 1, server[24];
    transfer(fd, &shared, 1, 1);
    transfer(fd, server, sizeof(server), 0);
    unsigned width = (server[0] << 8) | server[1];
    unsigned height = (server[2] << 8) | server[3];
    uint32_t nameLength = integer32(server + 20);
    require(width > 0 && height > 0 && width <= 8192 && height <= 8192 && nameLength <= 4096,
            "Invalid RFB server initialization");
    char name[4096];
    transfer(fd, name, nameLength, 0);
    printf("{\"authenticated\":true,\"securityType\":%u,\"width\":%u,\"height\":%u}\n", selected, width, height);
    close(fd);
    return 0;
}
