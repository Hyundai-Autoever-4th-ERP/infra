pipeline {
    agent { label 'erp-docker' }
    options {
        disableConcurrentBuilds()
        timeout(time: 20, unit: 'MINUTES')
    }
    parameters {
        string(name: 'EKS_DIGEST', defaultValue: '', description: '시연에 사용할 검증된 Gateway ECR 이미지 digest')
        booleanParam(name: 'DEPLOY', defaultValue: false, description: 'main 빌드를 ECR에 올리고 시연 클러스터의 기존 Gateway를 갱신')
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
                sh 'python3 -B ci/test-gateway-recovery.py && python3 -B ci/test-blue-green.py RecoveryTest'
                sh 'docker build -f api-gateway/Dockerfile -t "$LOCAL_IMAGE" .'
            }
        }
        stage('Gateway health') {
            steps {
                sh './ci/check-gateway.sh "$LOCAL_IMAGE"'
            }
        }
        stage('Publish and deploy') {
            when { allOf { branch 'main'; expression { params.DEPLOY } } }
            steps {
                withEnv(['DEPLOYMENT_NAME=api-gateway', 'CONTAINER_NAME=api-gateway']) {
                        sh 'sh resources/erp/deploy-image.sh'
                    }
            }
        }
    }
    post {
        always {
            sh 'if [ -n "${LOCAL_IMAGE:-}" ]; then docker image rm "$LOCAL_IMAGE" >/dev/null 2>&1 || true; fi'
        }
    }
}
