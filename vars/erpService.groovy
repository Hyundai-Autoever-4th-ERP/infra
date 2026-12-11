def call(String service) {
    pipeline {
        agent none
        options {
            disableConcurrentBuilds()
        }
        parameters {
            booleanParam(name: 'REDEPLOY_DEV', defaultValue: false, description: '이미 배포를 시도한 main 커밋을 개발 서버에 다시 배포')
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
                        expression { env.DEV_INSTANCE_ID?.trim() }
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
        }
    }
}
