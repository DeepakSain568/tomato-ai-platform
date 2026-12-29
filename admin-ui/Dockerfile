FROM node:22-alpine AS build
WORKDIR /app
COPY package*.json ./
RUN npm install
COPY . .
RUN npm run build

FROM nginx:1.27-alpine
ENV NGINX_RESOLVER=127.0.0.11
ENV GATEWAY_URL=http://gateway:8080
ENV GATEWAY_HOST=gateway:8080
ENV CONTROL_PLANE_URL=http://control-plane:8001
ENV CONTROL_PLANE_HOST=control-plane:8001
ENV DEFAULT_ADMIN_TOKEN="Deepak@#123"
ENV NGINX_ENVSUBST_FILTER=_URL|_HOST|_RESOLVER
COPY nginx.conf /etc/nginx/templates/default.conf.template
COPY --from=build /app/dist /usr/share/nginx/html
