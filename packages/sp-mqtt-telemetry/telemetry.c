/*
 * Observe Mosquitto 2.1 connect and disconnect events.
 *
 * This plugin does not register authentication or ACL callbacks. It does not
 * read a password. A denial whose client id is null is not delivered by the
 * broker, so those attempts are not reported.
 *
 * Build inside eclipse-mosquitto:2.1.4-alpine. A host glibc build is not an artifact.
 */

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <mosquitto.h>
#include <openssl/hmac.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/random.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <time.h>
#include <unistd.h>

#define PLUGIN_NAME "sp-mqtt-telemetry"
#define PLUGIN_VERSION "1"
#define CAPACITY 1024
#define HEADER_SIZE 16
#define SLOT_SIZE 336
#define PAYLOAD_SIZE 469
#define USERNAME_LEN 128
#define REFERENCE_LEN 192
#define STATE_STABLE 1
#define STATE_EXCLUDED 3
#define KIND_CONNECT 1
#define KIND_DENIAL 2
#define KIND_BEACON 3
#define KIND_SESSION 4

static const unsigned char CONTEXT[] = "sp-mqtt-telemetry/v1";

static mosquitto_plugin_id_t *plugin_id;
static int socket_fd = -1;
static int map_fd = -1;
static unsigned char *mapping;
static size_t map_length;
static unsigned char key[64];
static unsigned int key_length;
static unsigned char instance[16];
static uint64_t sequence;
static uint64_t connects_seen;
static uint64_t connects_sent;
static uint64_t connects_dropped;
static uint64_t unattributed_sent;
static uint64_t excluded_sent;
static uint64_t beacons_sent;
static uint64_t beacons_dropped;
static uint64_t invalid_refused;
static char socket_path[108];
static char key_path[256];
static char map_path[256];

static void put_u16(unsigned char *dest, unsigned value)
{
	dest[0] = (unsigned char)value;
	dest[1] = (unsigned char)(value >> 8);
}

static void put_u64(unsigned char *dest, uint64_t value)
{
	for(int index = 0; index < 8; index++){
		dest[index] = (unsigned char)(value >> (8 * index));
	}
}

static uint64_t now_ms(void)
{
	struct timespec clock;
	if(clock_gettime(CLOCK_REALTIME, &clock) != 0){
		return 0;
	}
	return (uint64_t)clock.tv_sec * 1000u + (uint64_t)clock.tv_nsec / 1000000u;
}

static void copy_option(char *dest, size_t size, const struct mosquitto_opt *option)
{
	snprintf(dest, size, "%s", option->value);
}

static int open_socket(void)
{
	struct sockaddr_un address;

	if(socket_fd >= 0 || socket_path[0] == '\0'){
		return socket_fd;
	}
	socket_fd = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
	if(socket_fd < 0){
		return -1;
	}
	memset(&address, 0, sizeof(address));
	address.sun_family = AF_UNIX;
	snprintf(address.sun_path, sizeof(address.sun_path), "%s", socket_path);
	if(connect(socket_fd, (struct sockaddr *)&address, sizeof(address)) != 0){
		close(socket_fd);
		socket_fd = -1;
		return -1;
	}
	fcntl(socket_fd, F_SETFL, O_NONBLOCK);
	return socket_fd;
}

static void load_key(void)
{
	int fd;
	ssize_t count;

	if(key_path[0] == '\0'){
		return;
	}
	fd = open(key_path, O_RDONLY | O_CLOEXEC);
	if(fd < 0){
		key_length = 0;
		return;
	}
	count = read(fd, key, sizeof(key));
	close(fd);
	key_length = count > 0 ? (unsigned int)count : 0;
}

static void load_map(void)
{
	struct stat info;

	if(mapping != NULL || map_path[0] == '\0'){
		return;
	}
	map_fd = open(map_path, O_RDONLY | O_CLOEXEC);
	if(map_fd < 0){
		return;
	}
	if(fstat(map_fd, &info) != 0 || info.st_size < HEADER_SIZE + SLOT_SIZE){
		close(map_fd);
		map_fd = -1;
		return;
	}
	map_length = (size_t)info.st_size;
	mapping = mmap(NULL, map_length, PROT_READ, MAP_SHARED, map_fd, 0);
	if(mapping == MAP_FAILED){
		mapping = NULL;
		close(map_fd);
		map_fd = -1;
	}
}

static void read_reference(const char *username, char *reference, size_t reference_size)
{
	size_t name_len;

	snprintf(reference, reference_size, "unattributed");
	if(mapping == NULL || username == NULL || username[0] == '\0'){
		return;
	}
	name_len = strnlen(username, USERNAME_LEN + 1);
	if(name_len == 0 || name_len > USERNAME_LEN){
		return;
	}
	for(int index = 0; index < CAPACITY; index++){
		unsigned char *slot = mapping + HEADER_SIZE + (size_t)index * SLOT_SIZE;
		uint64_t seq1;
		uint64_t seq2;
		unsigned char state;
		if((size_t)(slot - mapping) + SLOT_SIZE > map_length){
			return;
		}
		seq1 = __atomic_load_n((uint64_t *)slot, __ATOMIC_ACQUIRE);
		state = slot[8];
		seq2 = __atomic_load_n((uint64_t *)slot, __ATOMIC_ACQUIRE);
		if(seq1 != seq2 || (seq1 & 1u) != 0 || (state != STATE_STABLE && state != STATE_EXCLUDED)){
			continue;
		}
		if(memcmp(slot + 16, username, name_len) == 0 && slot[16 + name_len] == '\0'){
			if(state == STATE_EXCLUDED){
				snprintf(reference, reference_size, "excluded");
				return;
			}
			size_t ref_len = strnlen((char *)slot + 144, REFERENCE_LEN);
			if(ref_len > 0 && ref_len < reference_size){
				memcpy(reference, slot + 144, ref_len);
				reference[ref_len] = '\0';
			}
			return;
		}
	}
}

static void fill_identity(unsigned char *payload, int kind, const char *username, const char *address, int port, const char *reference)
{
	size_t user_len = username == NULL ? 0 : strnlen(username, USERNAME_LEN);
	size_t addr_len = address == NULL ? 0 : strnlen(address, 45);
	size_t ref_len = reference == NULL ? 0 : strnlen(reference, REFERENCE_LEN);
	uint64_t current = __atomic_add_fetch(&sequence, 1, __ATOMIC_RELAXED);

	memset(payload, 0, PAYLOAD_SIZE);
	payload[0] = 1;
	payload[1] = (unsigned char)kind;
	memcpy(payload + 2, instance, 16);
	put_u64(payload + 18, current);
	put_u64(payload + 26, now_ms());
	payload[34] = (unsigned char)user_len;
	if(user_len){
		memcpy(payload + 35, username, user_len);
	}
	payload[163] = (unsigned char)addr_len;
	if(addr_len){
		memcpy(payload + 164, address, addr_len);
	}
	put_u16(payload + 209, (unsigned)(port < 0 ? 0 : port));
	payload[211] = (unsigned char)ref_len;
	if(ref_len){
		memcpy(payload + 212, reference, ref_len);
	}
	put_u64(payload + 405, connects_seen);
	put_u64(payload + 413, connects_sent);
	put_u64(payload + 421, connects_dropped);
	put_u64(payload + 429, unattributed_sent);
	put_u64(payload + 437, beacons_sent);
	put_u64(payload + 445, beacons_dropped);
	put_u64(payload + 453, invalid_refused);
	put_u64(payload + 461, excluded_sent);
}

static void transmit(const unsigned char *payload)
{
	unsigned char packet[32 + PAYLOAD_SIZE];
	unsigned int digest_len = 32;
	unsigned char signed_input[sizeof(CONTEXT) + PAYLOAD_SIZE];

	if(key_length == 0 || socket_fd < 0){
		if(payload[1] == KIND_BEACON){
			beacons_dropped++;
		}else if(payload[1] == KIND_CONNECT){
			connects_dropped++;
		}
		return;
	}
	memcpy(signed_input, CONTEXT, sizeof(CONTEXT));
	memcpy(signed_input + sizeof(CONTEXT), payload, PAYLOAD_SIZE);
	if(HMAC(EVP_sha256(), key, (int)key_length, signed_input, sizeof(signed_input), packet, &digest_len) == NULL){
		return;
	}
	memcpy(packet + 32, payload, PAYLOAD_SIZE);
	if(send(socket_fd, packet, sizeof(packet), MSG_NOSIGNAL) != (ssize_t)sizeof(packet)){
		if(payload[1] == KIND_BEACON){
			beacons_dropped++;
		}else if(payload[1] == KIND_CONNECT){
			connects_dropped++;
		}
		/* The next tick reconnects. Connect and disconnect callbacks do not. */
		close(socket_fd);
		socket_fd = -1;
	}else if(payload[1] == KIND_BEACON){
		beacons_sent++;
	}else if(payload[1] == KIND_CONNECT){
		connects_sent++;
	}
}

static int connect_callback(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_connect *data = event_data;
	const char *username;
	const char *address;
	char reference[REFERENCE_LEN + 1];
	unsigned char payload[PAYLOAD_SIZE];

	(void)event;
	(void)userdata;
	connects_seen++;
	username = mosquitto_client_username(data->client);
	address = mosquitto_client_address(data->client);
	read_reference(username, reference, sizeof(reference));
	if(strcmp(reference, "unattributed") == 0){
		unattributed_sent++;
	}else if(strcmp(reference, "excluded") == 0){
		excluded_sent++;
	}
	fill_identity(payload, KIND_CONNECT, username, address, mosquitto_client_port(data->client), reference);
	transmit(payload);
	return MOSQ_ERR_SUCCESS;
}

static int disconnect_callback(int event, void *event_data, void *userdata)
{
	struct mosquitto_evt_disconnect *data = event_data;
	const char *username;
	const char *address;
	unsigned char payload[PAYLOAD_SIZE];
	int kind = data->reason == MOSQ_ERR_AUTH ? KIND_DENIAL : KIND_SESSION;

	(void)event;
	(void)userdata;
	username = mosquitto_client_username(data->client);
	address = mosquitto_client_address(data->client);
	fill_identity(payload, kind, username, address, mosquitto_client_port(data->client), "");
	transmit(payload);
	return MOSQ_ERR_SUCCESS;
}

static int tick_callback(int event, void *event_data, void *userdata)
{
	unsigned char payload[PAYLOAD_SIZE];

	(void)event;
	(void)event_data;
	(void)userdata;
	load_key();
	load_map();
	open_socket();
	fill_identity(payload, KIND_BEACON, "", "", 0, "");
	transmit(payload);
	return MOSQ_ERR_SUCCESS;
}

int mosquitto_plugin_version(int supported_version_count, const int *supported_versions)
{
	for(int index = 0; index < supported_version_count; index++){
		if(supported_versions[index] == 5){
			return 5;
		}
	}
	return -1;
}

int mosquitto_plugin_init(mosquitto_plugin_id_t *identifier, void **user_data, struct mosquitto_opt *opts, int opt_count)
{
	int rc;

	(void)user_data;
	plugin_id = identifier;
	mosquitto_plugin_set_info(identifier, PLUGIN_NAME, PLUGIN_VERSION);
	for(int index = 0; index < opt_count; index++){
		if(strcmp(opts[index].key, "socket") == 0){
			copy_option(socket_path, sizeof(socket_path), &opts[index]);
		}else if(strcmp(opts[index].key, "key") == 0){
			copy_option(key_path, sizeof(key_path), &opts[index]);
		}else if(strcmp(opts[index].key, "map") == 0){
			copy_option(map_path, sizeof(map_path), &opts[index]);
		}
	}
	if(getentropy(instance, sizeof(instance)) != 0){
		memset(instance, 0, sizeof(instance));
	}
	load_key();
	load_map();
	open_socket();
	rc = mosquitto_callback_register(plugin_id, MOSQ_EVT_CONNECT, connect_callback, NULL, NULL);
	if(rc){
		return rc;
	}
	rc = mosquitto_callback_register(plugin_id, MOSQ_EVT_DISCONNECT, disconnect_callback, NULL, NULL);
	if(rc){
		return rc;
	}
	return mosquitto_callback_register(plugin_id, MOSQ_EVT_TICK, tick_callback, NULL, NULL);
}

int mosquitto_plugin_cleanup(void *user_data, struct mosquitto_opt *opts, int opt_count)
{
	(void)user_data;
	(void)opts;
	(void)opt_count;
	if(mapping != NULL){
		munmap(mapping, map_length);
	}
	if(map_fd >= 0){
		close(map_fd);
	}
	if(socket_fd >= 0){
		close(socket_fd);
	}
	return MOSQ_ERR_SUCCESS;
}
