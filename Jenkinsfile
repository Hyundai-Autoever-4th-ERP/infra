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
                    sh ci/check-monitoring.sh
                    sh ci/test-pools.sh
                    sh ci/test-domain-recovery.sh
                    sh ci/test-ssm-deployment-history.sh
                    tar -cf - ci deploy monitoring | docker run --rm -i -w /workspace python:3.13-alpine sh -ec '
                        apk add --no-cache curl nodejs
                        tar -xf -
                        node --test ci/test-cors.cjs
                        sh ci/test-gateway-release.sh
                        python -B ci/test-gateway-recovery.py
                        python -B ci/test-dev-disk.py
                        python -B ci/test-jenkins-metrics.py
                        python -B ci/test-aws-alarms.py
                        python -B ci/test-cloud-metrics.py
                        python -B ci/test-external-watch.py
                        python -B ci/test-restore-check.py
                        python -B ci/test-restore-drill.py
                        python -B ci/test-business-probe.py
                        python -B ci/test-item-warmup.py
                        python -B ci/test-stack-watch.py
                        python -B ci/test-redis-metrics.py
                        python -B ci/test-ecr-retention.py
                        python -B ci/test-cost-budget.py
                        python -B ci/test-db-sessions.py
                        python -B ci/test-gateway-sales-smoke.py
                        python -B ci/test-blue-green.py RecoveryTest
                    '
                '''
                sh 'docker build -f api-gateway/Dockerfile -t "$LOCAL_IMAGE" .'
            }
        }
        stage('Gateway health') {
            steps {
                sh './ci/check-gateway.sh "$LOCAL_IMAGE"'
            }
        }
    }
    post {
        always {
            sh 'if [ -n "${LOCAL_IMAGE:-}" ]; then docker image rm "$LOCAL_IMAGE" >/dev/null 2>&1 || true; fi'
        }
    }
}
