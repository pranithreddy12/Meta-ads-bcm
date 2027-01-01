FROM postgres:17-alpine
RUN apk add --no-cache rclone
COPY docker/backup.sh /backup.sh
CMD ["sh", "/backup.sh"]
