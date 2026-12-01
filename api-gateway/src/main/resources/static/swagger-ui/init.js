// 문서에 기록된 컨테이너 주소 대신 브라우저가 접속한 Gateway로 요청한다.
function gatewayServer() {
  return {
    statePlugins: {
      spec: {
        wrapActions: {
          updateJson: original => spec => original({ ...spec, servers: [{ url: '/' }] })
        }
      }
    }
  };
}

SwaggerUIBundle({
  dom_id: '#swagger-ui',
  urls: [
    { name: '구매', url: '/docs/procurement' },
    { name: '사용자·인증', url: '/docs/auth' },
    { name: '부품', url: '/docs/item' },
    { name: '재고', url: '/docs/inventory' },
    { name: '판매', url: '/docs/sales' },
    { name: '알림', url: '/docs/notification' }
  ],
  presets: [SwaggerUIBundle.presets.apis, SwaggerUIStandalonePreset],
  plugins: [gatewayServer],
  layout: 'StandaloneLayout',
  validatorUrl: null
});
