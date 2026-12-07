def call(String service) {
    pipeline {
        agent none
        options {
            disableConcurrentBuilds()
        }
        parameters {
            booleanParam(name: 'REDEPLOY_DEV', defaultValue: false, description: '이미 배포를 시도한 main 커밋을 개발 서버에 다시 배포')
            string(name: 'EKS_DIGEST', defaultValue: '', description: '시연에 사용할 검증된 ECR 이미지 sha256 digest (비우면 현재 main 빌드 사용)')
            booleanParam(name: 'DEPLOY', defaultValue: false, description: 'main 빌드 성공 후 시연 클러스터 배포')
        }
        stages {
            stage('Test and build') {
                agent { label 'erp-ci-db' }
                options { timeout(time: 20, unit: 'MINUTES') }
                steps {
                    withEnv(["ERP_SERVICE=${service}"]) {
                        sh(script: libraryResource('erp/db-build.sh'))
                    }
                }
            }
            stage('Deploy to development') {
                when {
                    beforeAgent true
                    allOf {
                        branch 'main'
                        expression { !params.DEPLOY && env.DEV_INSTANCE_ID?.trim() }
                    }
                }
                agent { label 'erp-ci-db' }
                options { timeout(time: 20, unit: 'MINUTES') }
                steps {
                    script {
                        def deployScript = "${pwd(tmp: true)}/deploy-dev.sh"
                        writeFile(file: deployScript, text: libraryResource('erp/deploy-dev.sh'))
                        withEnv(["ERP_SERVICE=${service}", "ERP_DEV_DEPLOY_SCRIPT=${deployScript}",
                                 "ERP_REDEPLOY_DEV=${params.REDEPLOY_DEV == true}"]) {
                            sh(script: libraryResource('erp/deploy-dev-once.sh'))
                        }
                    }
                }
            }
            stage('Publish and deploy') {
                when {
                    beforeAgent true
                    allOf {
                        branch 'main'
                        expression { params.DEPLOY }
                    }
                }
                agent { label 'erp-docker' }
                options { timeout(time: 20, unit: 'MINUTES') }
                steps {
                    script {
                        env.LOCAL_IMAGE = "${service}:ci-${env.GIT_COMMIT}-${env.BUILD_NUMBER}"
                    }
                    withEnv(["DEPLOYMENT_NAME=${service}", "CONTAINER_NAME=${service}"]) {
                        script {
                            if (!params.EKS_DIGEST?.trim()) {
                                sh 'docker build -t "$LOCAL_IMAGE" .'
                            }
                        }
                        sh(script: libraryResource('erp/deploy-image.sh'))
                    }
                }
                post {
                    always {
                        sh 'if [ -n "${LOCAL_IMAGE:-}" ]; then docker image rm "$LOCAL_IMAGE" >/dev/null 2>&1 || true; fi'
                    }
                }
            }
        }
    }
}
