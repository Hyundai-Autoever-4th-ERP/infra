pipeline {
    agent { label 'erp-docker' }
    options {
        disableConcurrentBuilds()
        timeout(time: 20, unit: 'MINUTES')
    }
    stages {
        stage('Validate domain pipelines') {
            steps {
                script {
                    def library = readFile('vars/erpService.groovy').trim()
                    // The validator accepts a top-level pipeline, without the shared-library method.
                    def body = library.substring(library.indexOf('{') + 1, library.lastIndexOf('}'))
                    writeFile(file: '.erp-service.pipeline', text: body)
                    for (def file : ['.erp-service.pipeline', 'Jenkinsfile.dev', 'Jenkinsfile.sql']) {
                        if (!validateDeclarativePipeline(path: file)) {
                            error("파이프라인 문법 검사 실패: ${file}")
                        }
                    }
                }
            }
        }
        stage('Build') {
            steps {
                script {
                    env.LOCAL_IMAGE = "erp-gateway:ci-${env.GIT_COMMIT}-${env.BUILD_NUMBER}"
                }
                sh 'docker compose config --quiet'
                sh '''
                    sh ci/monitoring/check-monitoring.sh
                    sh ci/deploy/test-pools.sh
                    sh ci/deploy/test-domain-recovery.sh
                    sh ci/deploy/test-ssm-deployment-history.sh
                    tar -cf - ci deploy monitoring performance/business | docker run --rm -i -w /workspace python:3.13-alpine sh -ec '
                        apk add --no-cache curl nodejs
                        tar -xf -
                        sh ci/run-tests.sh
                    '
                '''
                sh 'docker build -f api-gateway/Dockerfile -t "$LOCAL_IMAGE" .'
            }
        }
        stage('Gateway health') {
            steps {
                sh './ci/gateway/check-gateway.sh "$LOCAL_IMAGE"'
            }
        }
    }
    post {
        always {
            sh 'if [ -n "${LOCAL_IMAGE:-}" ]; then docker image rm "$LOCAL_IMAGE" >/dev/null 2>&1 || true; fi'
        }
    }
}
