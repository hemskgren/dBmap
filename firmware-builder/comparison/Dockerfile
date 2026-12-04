# syntax=docker/dockerfile:1
FROM espressif/idf:v5.4.4@sha256:9ce51d4ace496845678065dc86f8e55fb9c25fc9f01f45597042afa7ed546926 AS baseline
COPY build-ear.sh /usr/local/bin/dbmap-build-ear
CMD ["/usr/local/bin/dbmap-build-ear"]

FROM espressif/idf:v6.1.1@sha256:2b4f966c37eaedc19542b0637a5f850b2eff9478d8e858192aa0073d92c2dc91 AS candidate
# Espressif registry releases: mqtt 1.1.0, cjson 1.7.19~2.
ADD --checksum=sha256:d1a6d513b24e5be13c84e9f29c67fa0021eef7082886f729d1b2580bc791eeda https://components.espressif.com/api/downloads/?object_id=a6c577eb-93d7-401b-aad9-6599978f5131&object_type=component /tmp/mqtt.zip
ADD --checksum=sha256:a87ffc378cefd2346eaca749a428679ef6627ace809a88cdd702c8be04356c47 https://components.espressif.com/api/downloads/?object_id=6abd1ce4-76b5-434f-b3c2-e0d51f6734f3&object_type=component /tmp/cjson.zip
RUN python3 -m zipfile -e /tmp/mqtt.zip /opt/dbmap-components \
    && python3 -m zipfile -e /tmp/cjson.zip /opt/dbmap-components \
    && mv /opt/dbmap-components/cjson /opt/dbmap-components/json
ENV DBMAP_COMPONENTS=/opt/dbmap-components
COPY build-ear.sh /usr/local/bin/dbmap-build-ear
CMD ["/usr/local/bin/dbmap-build-ear"]
